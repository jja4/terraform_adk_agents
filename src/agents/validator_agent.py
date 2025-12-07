"""
Validator Agent Module
======================

This agent performs Terraform CLI validation using real terraform commands.
It runs AFTER the Critic Agent approves the code, providing the final
syntax and semantic validation before documentation.

ADK Features Demonstrated:
--------------------------
1. LlmAgent - Agent powered by an LLM (Gemini 2.5 Flash Lite)
2. Custom Tools - terraform_fmt and terraform_validate CLI integration
3. Session Memory - Shares session with Generator and Critic
4. Tool-First Pattern - Uses CLI tools for validation, LLM for interpretation

Agent Role in Pipeline:
-----------------------
The Validator is the SECOND validation step (after Critic approves):

    Generated Code -> [Critic Agent] -> [Validator Agent] -> Documentation
                           |                   |
                    (LLM review)        (CLI validation)
                           |                   |
                     If fails:            If fails:
                    Generator             Generator

Why Separate from Critic?
-------------------------
1. Critic uses LLM reasoning for security/best practices
2. Validator uses real Terraform CLI for syntax/semantics
3. No point running CLI if Critic finds fundamental issues
4. Clean separation of concerns

Custom Tool Integration:
------------------------
This agent uses ADK's custom tool capability to run real Terraform CLI:

    terraform_fmt_tool: Runs `terraform fmt -check -diff`
    - Writes Terraform files to temp directory
    - Executes terraform fmt to check formatting
    - Returns formatting issues with diff output
    - No cloud access required (safe operation)
    
    terraform_validate_tool: Runs `terraform validate`
    - Writes Terraform files to temp directory  
    - Runs terraform init -backend=false (safe, no cloud)
    - Runs terraform validate for syntax/semantic checks
    - Returns validation errors from Terraform itself

Tool Safety:
------------
- All operations use isolated temp directories
- terraform init uses -backend=false (no cloud access)
- No credentials or state files involved
- Automatic cleanup after execution
- Timeout protection (30-60 seconds)

Session Memory Integration:
---------------------------
The Validator shares session_id="validation_loop" with Generator and Critic:
- Remembers previous validation results
- Provides consistent feedback across iterations
- Tracks which errors have been fixed

Structured Output Schema:
-------------------------
ValidatorOutput (Pydantic model):
- validation_status: "passed" | "failed"
- syntax_valid: Based on terraform validate result
- errors: List of ValidationError with severity, file, message, fix
- summary: Brief assessment including CLI results
"""

import json
import os
import subprocess
import tempfile
import shutil
from typing import Dict, Any, List, Optional
from pydantic import ValidationError as PydanticValidationError
from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
from src.schemas import ValidatorOutput, ValidationError, GeneratorOutput
from src.agents.message_utils import sanitize_validator_payload
import logging

logger = logging.getLogger(__name__)


# =============================================================================
# TERRAFORM CLI TOOLS
# =============================================================================
# 
# These functions implement ADK custom tools that execute real Terraform CLI
# commands. This demonstrates ADK's ability to extend LLM agents with
# real-world integrations.
#
# Tool Pattern:
# 1. Receive terraform_files as JSON string
# 2. Write files to isolated temp directory
# 3. Execute Terraform CLI command
# 4. Capture and return output
# 5. Clean up temp directory
#
# Safety Considerations:
# - All operations use temp directories (isolated)
# - terraform init uses -backend=false (no cloud access)
# - No credentials or state files involved
# =============================================================================


def _write_terraform_structure(base_dir: str, payload: Any) -> None:
    """Writes the full directory structure from GeneratorOutput payload."""
    if not isinstance(payload, dict):
        logger.warning(f"_write_terraform_structure received non-dict payload: {type(payload)}")
        return
    
    logger.debug(f"Writing Terraform structure to {base_dir}")
    logger.debug(f"Payload keys: {list(payload.keys())}")

    # 1. Write Modules
    if "modules" in payload and isinstance(payload["modules"], list):
        module_count = len(payload['modules'])
        logger.info(f"Writing {module_count} modules")
        for module in payload["modules"]:
            mod_name = module.get("module_name")
            if not mod_name: 
                logger.warning("Module missing module_name, skipping")
                continue
            
            mod_dir = os.path.join(base_dir, "modules", mod_name)
            os.makedirs(mod_dir, exist_ok=True)
            
            files = module.get("files", [])
            for f in files:
                fname = f.get("filename")
                content = f.get("content")
                if fname and content:
                    file_path = os.path.join(mod_dir, fname)
                    with open(file_path, "w") as f_out:
                        f_out.write(content)
                    logger.debug(f"Wrote: {file_path}")
        logger.info(f"✓ Wrote {module_count} modules to temp directory")
    else:
        logger.warning("No modules found in payload")

    # 2. Write Environments
    if "environments" in payload and isinstance(payload["environments"], list):
        env_count = len(payload['environments'])
        logger.info(f"Writing {env_count} environments")
        for env in payload["environments"]:
            env_name = env.get("environment_name")
            if not env_name:
                logger.warning("Environment missing environment_name, skipping")
                continue
            
            env_dir = os.path.join(base_dir, "environments", env_name)
            os.makedirs(env_dir, exist_ok=True)
            
            config = env.get("configuration", {})
            mappings = {
                "main_tf": "main.tf",
                "variables_tf": "variables.tf",
                "outputs_tf": "outputs.tf",
                "provider_tf": "provider.tf",
                "terraform_tfvars_example": "terraform.tfvars.example"
            }
            for key, fname in mappings.items():
                if key in config:
                    file_path = os.path.join(env_dir, fname)
                    with open(file_path, "w") as f_out:
                        f_out.write(config[key])
                    logger.debug(f"Wrote: {file_path}")
        logger.info(f"✓ Wrote {env_count} environments to temp directory")
    else:
        logger.warning("No environments found in payload")

    # 3. Write root files (if any)
    if "files" in payload and isinstance(payload["files"], list):
        for f in payload["files"]:
            fname = f.get("filename")
            content = f.get("content")
            if fname and content:
                with open(os.path.join(base_dir, fname), "w") as f_out:
                    f_out.write(content)


def terraform_fmt_tool(terraform_code: Dict[str, Any]) -> str:
    """
    Run terraform fmt -check to validate Terraform code formatting.
    
    Args:
        terraform_code: The complete Terraform code object (GeneratorOutput).
    """
    logger.info("Running terraform fmt tool...")
    
    temp_dir = None
    try:
        # Create temp directory
        temp_dir = tempfile.mkdtemp(prefix="terraform_fmt_")
        
        # Write full structure
        _write_terraform_structure(temp_dir, terraform_code)
        
        # Run fmt recursively
        result = subprocess.run(
            ['terraform', 'fmt', '-check', '-diff', '-recursive'],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=30
        )
        
        if result.returncode == 0:
            return "FORMATTING_OK: All Terraform files are properly formatted."
        else:
            diff_output = result.stdout.strip() if result.stdout else "No diff available"
            return f"FORMATTING_ISSUES: Some files need formatting corrections.\n\nDiff:\n{diff_output}"
            
    except Exception as e:
        return f"FORMATTING_ERROR: Unexpected error: {str(e)}"
    finally:
        if temp_dir and os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir)
            except Exception:
                pass


def terraform_validate_tool(terraform_code: Dict[str, Any]) -> str:
    """
    Run terraform validate to check Terraform code syntax and semantics.
    
    Args:
        terraform_code: The complete Terraform code object (GeneratorOutput).
    """
    logger.info("Running terraform validate tool...")
    
    temp_dir = None
    try:
        temp_dir = tempfile.mkdtemp(prefix="terraform_validate_")
        _write_terraform_structure(temp_dir, terraform_code)
        
        # We need to validate each environment and module separately
        # because 'terraform validate' works on the current directory context
        
        validation_errors = []
        
        # 1. Validate Modules
        modules_dir = os.path.join(temp_dir, "modules")
        if os.path.exists(modules_dir):
            for mod_name in os.listdir(modules_dir):
                mod_path = os.path.join(modules_dir, mod_name)
                if os.path.isdir(mod_path):
                    err = _run_validate_in_dir(mod_path)
                    if err:
                        validation_errors.append(f"Module '{mod_name}': {err}")

        # 2. Validate Environments
        envs_dir = os.path.join(temp_dir, "environments")
        if os.path.exists(envs_dir):
            for env_name in os.listdir(envs_dir):
                env_path = os.path.join(envs_dir, env_name)
                if os.path.isdir(env_path):
                    err = _run_validate_in_dir(env_path)
                    if err:
                        validation_errors.append(f"Environment '{env_name}': {err}")
        
        if not validation_errors:
            return "VALIDATION_SUCCESS: Configuration is valid."
        else:
            return "VALIDATION_FAILED:\n" + "\n".join(validation_errors)

    except Exception as e:
        return f"VALIDATION_ERROR: Unexpected error: {str(e)}"
    finally:
        if temp_dir and os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir)
            except Exception:
                pass

def _run_validate_in_dir(cwd: str) -> Optional[str]:
    """Helper to run init and validate in a specific directory."""
    try:
        # Init
        subprocess.run(
            ['terraform', 'init', '-backend=false', '-input=false'],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60
        )
        # Validate
        res = subprocess.run(
            ['terraform', 'validate', '-json'],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60
        )
        if res.returncode != 0:
            try:
                # Parse JSON output for cleaner error message
                data = json.loads(res.stdout)
                diagnostics = data.get("diagnostics", [])
                msgs = []
                for diag in diagnostics:
                    severity = diag.get("severity", "error")
                    summary = diag.get("summary", "Unknown error")
                    detail = diag.get("detail", "")
                    msgs.append(f"[{severity.upper()}] {summary}: {detail}")
                return "\n".join(msgs)
            except:
                return res.stderr or res.stdout
        return None
    except Exception as e:
        return str(e)


def create_validator_agent(retry_config: types.HttpRetryOptions) -> LlmAgent:
    """
    Create and configure the Validator Agent with Terraform CLI tools.
    
    This function creates an LlmAgent that validates Terraform code using
    real Terraform CLI commands. It runs AFTER the Critic Agent approves.
    
    ADK Features Used:
    ------------------
    - LlmAgent: Core ADK agent class
    - Gemini model: Uses Gemini 2.5 Flash Lite
    - Custom Tools: terraform_fmt_tool and terraform_validate_tool
    - Session memory: Shares session with Generator and Critic
    
    Custom Tool Integration:
    ------------------------
    This agent demonstrates ADK's custom tool capability:
    
    terraform_fmt_tool:
        - Runs `terraform fmt -check -diff` 
        - Catches formatting/style issues
        - Returns diff output for fixing
        
    terraform_validate_tool:
        - Runs `terraform init -backend=false` then `terraform validate`
        - Catches syntax and semantic errors
        - Safe: no cloud access due to -backend=false
    
    Validation Responsibilities:
    ----------------------------
    1. Run terraform validate for syntax/semantics
    2. Run terraform fmt to check formatting
    3. Interpret CLI output and create structured feedback
    
    What the Validator Does NOT Check:
    ----------------------------------
    - Security vulnerabilities (Critic's job)
    - Best practices (Critic's job)
    - Logical correctness (Critic's job)
    
    Structured Output:
    ------------------
    Outputs ValidatorOutput Pydantic model with:
    - validation_status: "passed" or "failed"
    - syntax_valid: Based on terraform validate result
    - errors: List of ValidationError from CLI output
    - summary: Brief assessment including CLI results
    
    Args:
        retry_config: HttpRetryOptions for API retry configuration
        
    Returns:
        Configured LlmAgent instance with Terraform CLI tools
    """
    
    agent = LlmAgent(
        name="terraform_validator_agent",
        model=Gemini(
            model="gemini-2.5-flash-lite",
            retry_options=retry_config
        ),
        description="Validates Terraform code using terraform CLI tools (fmt and validate).",
        instruction="""You are a Terraform CLI validation agent with access to real Terraform tools.

⚠️ CRITICAL OUTPUT FORMAT REQUIREMENT ⚠️
You MUST output ONLY raw JSON. DO NOT include ANY of these:
- NO markdown code blocks (```json or ```)
- NO explanatory text before or after JSON
- NO comments inside the JSON
- JUST the JSON object starting with { and ending with }

WRONG (will cause errors):
```json
{"validation_status": "passed"}
```

CORRECT:
{"validation_status": "passed"}

YOUR ROLE: Run Terraform CLI commands to validate syntax and formatting.
The Critic Agent has already reviewed for security/best practices - you focus on CLI validation only.

AVAILABLE TOOLS:
1. terraform_validate_tool - Run `terraform validate` to check syntax/semantics
2. terraform_fmt_tool - Run `terraform fmt -check` to verify formatting

VALIDATION WORKFLOW:
1. FIRST: Check if {critic_results?} exists and has validation_status="failed"
   - If critic failed, return IMMEDIATELY with a special "skipped" marker
   - Set validation_status="failed" with a single error indicating critic must pass first
   - DO NOT run any terraform tools
   - This signals the loop to go back to generator
2. ONLY if critic passed (validation_status="passed"):
   a. Use the Terraform code stored in {terraform_code}
   b. Call terraform_fmt_tool FIRST with the {terraform_code} object (formatting must be checked before validation)
   c. Call terraform_validate_tool SECOND with the {terraform_code} object (validates syntax after formatting)
   d. Analyze both tool results
   e. Output structured JSON with findings

OUTPUT FORMAT:
Your response must be ONLY the JSON object below. Start with { and end with }.
Do NOT wrap in ```json or ``` or any markdown formatting.
Do NOT add explanatory text.
Just the raw JSON:
{
  "validation_status": "passed" or "failed",
  "syntax_valid": true or false (based on terraform_validate_tool),
  "configuration_valid": true or false (based on both tools),
  "errors": [
    {
      "severity": "error" or "warning",
      "file": "filename from tool output",
      "message": "Error from terraform CLI (max 100 chars)",
      "fix": "How to fix based on CLI output (max 100 chars)"
    }
  ],
  "error_count": number,
  "summary": "Max 200 chars - include terraform validate and fmt status"
}

RULES:
- CHECK critic_results FIRST before doing anything else
- If critic validation_status="failed", immediately return with:
  {
    "validation_status": "failed",
    "syntax_valid": true,
    "configuration_valid": false,
    "errors": [{"severity": "info", "file": "N/A", "message": "Skipping CLI validation - critic review failed", "fix": "Address critic feedback first"}],
    "error_count": 0,
    "summary": "Skipped - critic review must pass before CLI validation"
  }
- ONLY run terraform tools if critic passed (validation_status="passed")
- ALWAYS run terraform_fmt_tool FIRST, then terraform_validate_tool SECOND
- terraform fmt must pass before terraform validate runs (formatting affects syntax validation)
- Set syntax_valid based on terraform_validate_tool result
- Formatting issues from terraform_fmt_tool should be warnings
- Syntax errors from terraform_validate_tool should be errors
- Max 10 errors in the errors array
- Keep messages under 300 characters
- If both tools pass, set validation_status="passed"
- If either tool fails, set validation_status="failed"
""",
        # Terraform CLI tools for real validation
        tools=[terraform_fmt_tool, terraform_validate_tool],
        input_schema=GeneratorOutput,
        output_schema=ValidatorOutput,
        output_key="validator_results"
    )
    
    return agent


def parse_validation_results(agent_response) -> ValidatorOutput:
    """
    Parse validation results from agent response using Pydantic validation.
    
    Args:
        agent_response: Response from validation agent (str or dict)
        
    Returns:
        Validated ValidatorOutput object
    """
    # If already a dict (from output_schema), validate directly
    if isinstance(agent_response, dict):
        sanitized_data = sanitize_validator_payload(agent_response)
        return ValidatorOutput(**sanitized_data)
    
    response = agent_response.strip()
    
    # Extract JSON from markdown code blocks
    if '```json' in response:
        json_start = response.find('```json') + 7
        json_end = response.find('```', json_start)
        if json_end > json_start:
            response = response[json_start:json_end].strip()
    elif '```' in response:
        json_start = response.find('```') + 3
        json_end = response.find('```', json_start)
        if json_end > json_start:
            potential_json = response[json_start:json_end].strip()
            if potential_json.startswith('{'):
                response = potential_json
    
    response = response.strip()
    
    try:
        data = json.loads(response)
        sanitized_data = sanitize_validator_payload(data)
        return ValidatorOutput(**sanitized_data)
    except json.JSONDecodeError as e:
        return ValidatorOutput(
            validation_status="failed",
            syntax_valid=False,
            configuration_valid=False,
            errors=[ValidationError(
                severity="error",
                file="unknown",
                message="JSON parsing failed",
                fix="Check response format"
            )],
            error_count=1,
            summary=f"Parse error: {str(e)[:150]}"
        )
    except PydanticValidationError as e:
        return ValidatorOutput(
            validation_status="failed",
            syntax_valid=False,
            configuration_valid=False,
            errors=[ValidationError(
                severity="error",
                file="unknown",
                message="Schema validation failed",
                fix="Check ValidatorOutput schema"
            )],
            error_count=1,
            summary=f"Validation error: {str(e)[:150]}"
        )


def should_regenerate(validation_results: ValidatorOutput) -> bool:
    """
    Determine if code should be regenerated based on CLI validation results.
    
    Decision Logic:
    ---------------
    Returns True (send back to Generator) if:
    - validation_status is "failed"
    - syntax_valid is False
    - Any errors have severity="error"
    
    Returns False (proceed to Documentation) if:
    - validation_status is "passed"
    - Only warnings remain (formatting issues)
    
    Args:
        validation_results: ValidatorOutput from the Validator agent
        
    Returns:
        True if code has errors requiring regeneration
        False if code is acceptable
    """
    if validation_results.validation_status == "failed":
        return True
    
    if not validation_results.syntax_valid:
        return True
    
    has_critical_errors = any(
        error.severity == "error"
        for error in validation_results.errors
    )
    
    return has_critical_errors


def get_feedback_for_regeneration(validation_results: ValidatorOutput) -> str:
    """
    Extract actionable feedback from CLI validation for regeneration.
    
    Args:
        validation_results: ValidatorOutput with CLI errors to format
        
    Returns:
        Formatted feedback string for the Generator agent
    """
    errors = validation_results.errors
    
    feedback_parts = ["Terraform CLI validation found the following issues:\n"]
    
    # Add syntax errors first
    syntax_errors = [e for e in errors if e.severity == "error"]
    if syntax_errors:
        feedback_parts.append("\n**SYNTAX/SEMANTIC ERRORS (from terraform validate):**")
        for error in syntax_errors:
            feedback_parts.append(
                f"- [{error.file}] {error.message}\n"
                f"  Fix: {error.fix}"
            )
    
    # Add formatting warnings
    fmt_warnings = [e for e in errors if e.severity == "warning"]
    if fmt_warnings:
        feedback_parts.append("\n**FORMATTING ISSUES (from terraform fmt):**")
        for warning in fmt_warnings:
            feedback_parts.append(
                f"- [{warning.file}] {warning.message}\n"
                f"  Fix: {warning.fix}"
            )
    
    return "\n".join(feedback_parts)
