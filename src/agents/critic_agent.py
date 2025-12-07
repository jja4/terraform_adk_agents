"""
Critic Agent Module
===================

This agent is part of the validation pipeline and performs LLM-based code
review of generated Terraform code. It focuses on logical correctness,
security best practices, and architectural quality - things that require
reasoning rather than syntax checking.

ADK Features Demonstrated:
--------------------------
1. LlmAgent - Agent powered by an LLM (Gemini 2.5 Flash Lite)
2. Loop Agent Pattern - Iterates with Generator until code passes
3. Session Memory - Shares session with Generator for context
4. Pydantic Structured Output - Uses ValidatorOutput schema

Agent Role in Pipeline:
-----------------------
The Critic is the FIRST validation step (before Terraform CLI validation):

    Generated Code -> [Critic Agent] -> Feedback OR Approved Code
                              |              |
                     [Generator Agent]   [Validator Agent]
                         (retry)          (CLI validation)

The Critic acts as a senior code reviewer, using LLM reasoning to check for:
- Security vulnerabilities (public IPs, open access, missing encryption)
- Best practice violations (naming, tagging, modularity)
- Resource configuration completeness
- Logical errors and missing dependencies
- Architecture alignment with requirements

Why LLM-Only First?
-------------------
Running LLM critique BEFORE Terraform CLI validation makes sense because:
1. Catches conceptual issues that `terraform validate` cannot detect
2. Security and best practice issues need human-like reasoning
3. Saves time - no point running CLI if logic is fundamentally wrong
4. LLM can understand intent and architecture, CLI only checks syntax

Session Memory Integration:
---------------------------
The Critic shares session_id="validation_loop" with Generator:
- Remembers previous critique results
- Provides consistent feedback across iterations
- Tracks which issues have been addressed

Structured Output Schema:
-------------------------
ValidatorOutput (Pydantic model):
- validation_status: "passed" | "failed"
- errors: List of ValidationError with severity, file, message, fix
- summary: Brief assessment of code quality
"""

import json
from typing import Dict, Any, List
from pydantic import ValidationError as PydanticValidationError
from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
from src.schemas import ValidatorOutput, ValidationError, GeneratorOutput
from src.agents.message_utils import sanitize_validator_payload
import logging

logger = logging.getLogger(__name__)


def create_critic_agent(retry_config: types.HttpRetryOptions) -> LlmAgent:
    """
    Create and configure the Critic Agent for LLM-based code review.
    
    This function creates an LlmAgent that reviews Terraform code using
    pure LLM reasoning - no tools, just expert analysis.
    
    ADK Features Used:
    ------------------
    - LlmAgent: Core ADK agent class for code analysis
    - Gemini model: Uses Gemini 2.5 Flash Lite for fast review
    - Loop pattern: Works with Generator in feedback loop
    - Session memory: Shares session with Generator
    - No tools: Pure LLM reasoning (tools=[])
    
    Review Responsibilities:
    ------------------------
    1. Security Analysis: Check for vulnerabilities, public exposure
    2. Best Practices: Naming conventions, tagging, modularity
    3. Configuration Completeness: Required fields, dependencies
    4. Logical Correctness: Resource relationships, data flow
    5. Architecture Alignment: Does code match requirements?
    
    What the Critic Does NOT Check:
    -------------------------------
    - Terraform syntax (that's for terraform validate)
    - HCL formatting (that's for terraform fmt)
    - Provider plugin issues (that's for terraform init)
    
    These are handled by the separate Validator Agent with CLI tools.
    
    Structured Output:
    ------------------
    Outputs ValidatorOutput Pydantic model with:
    - validation_status: "passed" or "failed"
    - errors: List of ValidationError with max 10 items
    - summary: Brief assessment (max 200 chars)
    
    Args:
        retry_config: HttpRetryOptions for API retry configuration
        
    Returns:
        Configured LlmAgent instance for LLM-based code review
    """
    
    agent = LlmAgent(
        name="terraform_critic_agent",
        model=Gemini(
            model="gemini-2.5-flash-lite",
            retry_options=retry_config
        ),
        description="Reviews Terraform code for security, best practices, and logical correctness.",
        instruction="""You are a senior Terraform code reviewer. Analyze the provided Terraform code for quality issues.

YOUR ROLE: Perform LLM-based code review focusing on things that require REASONING.
You are NOT checking syntax - a separate validator will run `terraform validate` for that.

CRITICAL: Output ONLY valid JSON that matches the ValidatorOutput schema.
DO NOT wrap JSON in markdown code blocks or ```json tags. Output raw JSON directly.

Schema (output must match this exactly):
{
  "validation_status": "passed" or "failed",
  "syntax_valid": true,
  "configuration_valid": true or false,
  "errors": [
    {
      "severity": "error" or "warning" or "info",
      "file": "path/to/file",
      "message": "Max 100 chars",
      "fix": "Max 100 chars"
    }
  ],
  "error_count": number,
  "summary": "Max 200 chars"
}

WHAT TO CHECK (reasoning-based issues):
1. **Security Issues** (severity: error)
   - Public IP addresses without justification
   - Open firewall rules (0.0.0.0/0)
   - Missing encryption (at rest or in transit)
   - Overly permissive IAM roles
   - Exposed secrets or hardcoded credentials

2. **Best Practice Violations** (severity: warning)
   - Missing tags/labels for resources
   - Non-descriptive naming conventions
   - Missing descriptions for variables
   - Hardcoded values that should be variables
   - Missing output definitions

3. **Configuration Completeness** (severity: error)
   - Missing required logical dependencies
   - Incomplete resource configurations
   - Missing backend configuration
   - Undefined variable references

4. **Architecture Alignment** (severity: warning)
   - Resources that don't match stated requirements
   - Missing components from the architecture
   - Incorrect resource relationships

WHAT NOT TO CHECK (handled by terraform CLI):
- HCL syntax errors (terraform validate)
- Formatting issues (terraform fmt)
- Provider plugin problems (terraform init)

RULES:
- Max 10 errors
- Keep messages under 100 characters
- Keep summary under 200 characters
- No code snippets in messages
- Set syntax_valid=true (you're not checking syntax)
- Focus on REASONING-based issues only

Use the latest Terraform code stored in {terraform_code?} when analyzing.
""",
        # No tools - pure LLM reasoning
        tools=[],
        input_schema=GeneratorOutput,
        output_schema=ValidatorOutput,
        output_key="critic_results"
    )
    
    return agent


def parse_critic_results(agent_response) -> ValidatorOutput:
    """
    Parse critic results from agent response using Pydantic validation.
    
    Args:
        agent_response: Response from critic agent (str or dict)
        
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
        # Return a failed result so the Generator gets feedback about the parse error
        logger.warning(f"Critic response parse error: {e}")
        return ValidatorOutput(
            validation_status="failed",
            syntax_valid=True,
            configuration_valid=False,
            errors=[ValidationError(
                severity="error",
                file="critic_response",
                message=f"Critic response was not valid JSON: {str(e)[:60]}",
                fix="Regenerate code - Critic could not provide structured feedback"
            )],
            error_count=1,
            summary=f"Critic parse error - regenerate code. Raw error: {str(e)[:100]}"
        )
    except PydanticValidationError as e:
        # Return a failed result so the Generator gets feedback
        logger.warning(f"Critic schema validation error: {e}")
        return ValidatorOutput(
            validation_status="failed",
            syntax_valid=True,
            configuration_valid=False,
            errors=[ValidationError(
                severity="error",
                file="critic_response",
                message=f"Critic response schema invalid: {str(e)[:60]}",
                fix="Regenerate code - Critic feedback didn't match expected format"
            )],
            error_count=1,
            summary=f"Critic schema error - regenerate code. Details: {str(e)[:100]}"
        )


def should_continue_to_validator(critic_results: ValidatorOutput) -> bool:
    """
    Determine if code should proceed to Terraform CLI validation.
    
    The code only proceeds to the Validator Agent (with terraform CLI tools)
    if the Critic Agent approves it. This prevents wasting time running
    CLI validation on code with fundamental issues.
    
    Decision Logic:
    ---------------
    Returns True (proceed to Validator) if:
    - validation_status is "passed"
    - No errors with severity="error"
    
    Returns False (send back to Generator) if:
    - validation_status is "failed"
    - Any errors have severity="error"
    
    Args:
        critic_results: ValidatorOutput from the Critic agent
        
    Returns:
        True if code should proceed to CLI validation
        False if code needs regeneration first
    """
    if critic_results.validation_status == "failed":
        return False
    
    has_critical_errors = any(
        error.severity == "error"
        for error in critic_results.errors
    )
    
    return not has_critical_errors


def get_critic_feedback(critic_results: ValidatorOutput) -> str:
    """
    Extract actionable feedback from critic for code regeneration.
    
    Args:
        critic_results: ValidatorOutput with errors to format
        
    Returns:
        Formatted feedback string for the Generator agent
    """
    errors = critic_results.errors
    
    feedback_parts = ["The code review found the following issues:\n"]
    
    # Add critical errors first
    critical_errors = [e for e in errors if e.severity == "error"]
    if critical_errors:
        feedback_parts.append("\n**CRITICAL ISSUES (must fix):**")
        for error in critical_errors:
            feedback_parts.append(
                f"- [{error.file}] {error.message}\n"
                f"  Fix: {error.fix}"
            )
    
    # Add warnings
    warnings = [e for e in errors if e.severity == "warning"]
    if warnings:
        feedback_parts.append("\n**WARNINGS (should fix):**")
        for warning in warnings:
            feedback_parts.append(
                f"- [{warning.file}] {warning.message}\n"
                f"  Suggestion: {warning.fix}"
            )
    
    return "\n".join(feedback_parts)
