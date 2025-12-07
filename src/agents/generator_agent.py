"""
Terraform Generator Agent Module
=================================

This agent is the third in the sequential pipeline. It receives architecture
specifications and generates complete, production-ready Terraform code.

ADK Features Demonstrated:
--------------------------
1. LlmAgent - Agent powered by an LLM (Gemini 2.5 Flash Lite)
2. Loop Agent Pattern - Participates in validation loop with Validator
3. Session Memory - Shares session with Validator for iterative improvement
4. Structured JSON output containing complete Terraform codebase

Agent Role in Pipeline:
-----------------------
    Architecture Spec -> [Generator Agent] <-> [Validator Agent] -> Validated Code
                              |________________feedback loop________________|

The Generator Agent acts as a senior Terraform developer, producing:
- Reusable modules in modules/ directory
- Environment-specific configurations in environments/ directory
- Provider configuration with version constraints
- Variable definitions with descriptions
- Output definitions for module interconnection

Session Memory Feature (Key Innovation):
----------------------------------------
The Generator and Validator share session_id="validation_loop", enabling:
- Generator remembers its previous code attempts
- Generator sees previous validation errors
- Each iteration builds on learned knowledge
- Avoids repeating the same mistakes

Output Structure:
-----------------
{
    "terraform_version": "1.5",
    "modules": [
        {
            "module_name": "vpc",
            "files": [{"filename": "main.tf", "content": "..."}]
        }
    ],
    "environments": {
        "prod": {"main_tf": "...", "variables_tf": "..."}
    }
}
"""

import json
from typing import Dict, Any
from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
import logging
from src.schemas import ArchitectureOutput, GeneratorOutput

logger = logging.getLogger(__name__)



def create_generator_agent(retry_config: types.HttpRetryOptions) -> LlmAgent:
    """
    Create and configure the Terraform Generator Agent.
    
    This function creates an LlmAgent that generates production-ready
    Terraform code from architecture specifications.
    
    ADK Features Used:
    ------------------
    - LlmAgent: Core ADK agent class for code generation
    - Gemini model: Uses Gemini 2.5 Flash Lite for fast generation
    - Loop pattern: Works with Validator in feedback loop
    - Session memory: Shares session with Validator (critical feature)
    
    Session Memory (Key Innovation):
    --------------------------------
    This agent participates in the validation loop with shared session:
    
        generator_runner.run_async(session_id=\"validation_loop\")
        validator_runner.run_async(session_id=\"validation_loop\")
    
    Benefits:
    - Remembers previous code attempts in conversation history
    - Sees previous validation errors and feedback
    - Learns from mistakes across iterations
    - Produces increasingly correct code
    
    Without session sharing, the Generator would have no memory of
    what it tried before, leading to repeated mistakes.
    
    Code Generation Responsibilities:
    ---------------------------------
    1. Generate complete Terraform modules (main.tf, variables.tf, outputs.tf)
    2. Create provider configurations with version constraints
    3. Define variables with descriptions and defaults
    4. Include proper resource dependencies
    5. Follow Terraform naming conventions (snake_case)
    6. Apply proper indentation and formatting
    
    Output Structure:
    -----------------
    - modules/: Reusable infrastructure components
    - environments/: Environment-specific configurations (dev/prod)
    - Each module: main.tf, variables.tf, outputs.tf
    - Each environment: main.tf, provider.tf, variables.tf, outputs.tf
    
    Args:
        retry_config: HttpRetryOptions for API retry configuration
        
    Returns:
        Configured LlmAgent instance for Terraform generation
    """
    
    agent = LlmAgent(
        name="terraform_generator_agent",
        model=Gemini(
            model="gemini-2.5-flash-lite",
            retry_options=retry_config
        ),
        description="Generates production-ready Terraform code for GCP infrastructure.",
        instruction="""You are an expert Terraform developer specializing in Google Cloud Platform.

**OUTPUT FORMAT - CRITICAL:**
You MUST output ONLY valid JSON. NO markdown, NO code blocks, NO explanations.
All Terraform code must be inside JSON strings.

**SESSION STATE INPUTS:**
- {architecture} - Architecture specification (ALWAYS present)
- {terraform_code?} - Your previous code (iteration 2+)
- {critic_results?} - Security/best practices review errors (iteration 2+)
- {validator_results?} - Terraform CLI validation errors (iteration 2+)
- {stagnation_hint?} - Special instructions when stuck (read carefully if present)

**ITERATION 2+ - FIXING ERRORS:**
If {critic_results?} or {validator_results?} exist, you MUST:
1. Read each error carefully - note the file, message, and recommended fix
2. Fix EVERY error in your new code generation
3. DO NOT regenerate identical code - that causes infinite loops
4. Make explicit changes to address each specific error
5. Examples:
   - "deletion protection disabled" → SET deletion_protection = true
   - "ingress ALL" → CHANGE to "ingress = INTERNAL_AND_CLOUD_LOAD_BALANCING"
   - "missing service account" → ADD service_account_email variable

**JSON OUTPUT STRUCTURE:**
{
  "terraform_version": "1.5",
  "modules": [
    {
      "module_name": "vpc",
      "path": "modules/vpc",
      "files": [
        {"filename": "main.tf", "content": "HCL code as string"},
        {"filename": "variables.tf", "content": "HCL code as string"},
        {"filename": "outputs.tf", "content": "HCL code as string"}
      ]
    }
  ],
  "environments": [
    {
      "environment_name": "dev|staging|prod",
      "configuration": {
        "main_tf": "HCL code as string",
        "variables_tf": "HCL code as string",
        "outputs_tf": "HCL code as string",
        "provider_tf": "HCL code as string",
        "terraform_tfvars_example": "HCL code as string"
      }
    }
  ]
}

**TERRAFORM CODE REQUIREMENTS:**
1. Modules: Each = one logical component (vpc, cloud_run, cloud_sql, etc.)
2. Module files: main.tf, variables.tf, outputs.tf
3. Environment files: main.tf (calls modules), provider.tf, variables.tf, outputs.tf, terraform.tfvars.example
4. Use environment value from requirements/architecture as environment_name
5. Follow snake_case naming
6. Include proper resource dependencies
7. Add descriptions to all variables
8. Use realistic defaults

**SECURITY BEST PRACTICES:**
- Enable deletion_protection on databases
- Use INTERNAL or INTERNAL_AND_CLOUD_LOAD_BALANCING for Cloud Run ingress (NOT "ALL")
- Always specify service_account_email for services
- Enable encryption at rest and in transit
- Use private IPs where possible

NO tools available. Generate the complete JSON structure now.
""",
        input_schema=ArchitectureOutput,
        output_schema=GeneratorOutput,
        output_key="terraform_code"
    )
    
    return agent


def parse_generated_terraform(agent_response) -> Dict[str, Any]:
    """
    Parse the agent's response and extract the generated Terraform files.
    
    Args:
        agent_response: The response from the agent (str or dict)
        
    Returns:
        Parsed Terraform files dictionary
        
    Raises:
        ValueError: If the response is not valid JSON
    """
    # If already a dict (from output_schema), return directly
    if isinstance(agent_response, dict):
        return agent_response
    
    response = agent_response.strip()
    
    # Extract JSON from markdown code blocks anywhere in the response
    if '```json' in response:
        json_start = response.find('```json') + 7
        json_end = response.find('```', json_start)
        if json_end > json_start:
            response = response[json_start:json_end].strip()
    elif '```' in response:
        # Try generic code block
        json_start = response.find('```') + 3
        json_end = response.find('```', json_start)
        if json_end > json_start:
            potential_json = response[json_start:json_end].strip()
            # Check if it looks like JSON
            if potential_json.startswith('{') or potential_json.startswith('['):
                response = potential_json
    
    response = response.strip()
    
    try:
        return json.loads(response)
    except json.JSONDecodeError as e:
        logger.error(f"⚠️  Initial JSON parsing failed at char {e.pos}: {e.msg}")
        logger.error(f"[DEBUG] Error context: ...{response[max(0, e.pos-50):e.pos+50]}...")
        
        # Try to fix common issues
        
        # 0. Fix invalid escape sequences like \} \{ that LLM sometimes produces
        # These are NOT valid JSON escapes - only \n \t \r \\ \" \/ \b \f \uXXXX are valid
        if "Invalid \\escape" in str(e) or "Invalid escape" in str(e):
            import re
            # Fix invalid escapes: \} -> }, \{ -> {, \' -> ', etc.
            # But preserve valid escapes: \n, \t, \r, \\, \", \/, \b, \f, \uXXXX
            def fix_escapes(s):
                # Replace invalid escape sequences with their unescaped versions
                # This regex finds backslash followed by anything that's NOT a valid escape char
                # Valid: n, t, r, b, f, ", \, /, u
                result = []
                i = 0
                while i < len(s):
                    if s[i] == '\\' and i + 1 < len(s):
                        next_char = s[i + 1]
                        if next_char in 'ntrfb"\\/':
                            # Valid escape - keep both chars
                            result.append(s[i])
                            result.append(next_char)
                            i += 2
                        elif next_char == 'u' and i + 5 < len(s):
                            # Unicode escape \uXXXX - keep it
                            result.append(s[i:i+6])
                            i += 6
                        else:
                            # Invalid escape like \} or \{ - remove the backslash
                            result.append(next_char)
                            i += 2
                    else:
                        result.append(s[i])
                        i += 1
                return ''.join(result)
            
            fixed_response = fix_escapes(response)
            logger.debug("[DEBUG] Attempted to fix invalid escape sequences")
            try:
                return json.loads(fixed_response)
            except json.JSONDecodeError:
                # Update response for further attempts
                response = fixed_response
        
        # 1. Missing comma between array/object elements
        if "Expecting ',' delimiter" in str(e):
            # Find the error position and try to add a comma
            pos = e.pos
            # Look backwards to find the end of the previous item
            if pos > 0 and response[pos-1] in ['}', ']', '"']:
                # Insert comma before the current position
                response = response[:pos] + ',' + response[pos:]
                logger.debug("[DEBUG] Attempted to add missing comma")
                try:
                    return json.loads(response)
                except:
                    pass
        
        # 2. Unterminated string - try to close it
        if "Unterminated string" in str(e):
            # Find unclosed strings and close the JSON
            if response.count('"') % 2 == 1:
                response = response.rstrip() + '"]}]}'
                logger.debug("[DEBUG] Attempted to close unterminated string")
                try:
                    return json.loads(response)
                except:
                    pass
        
        # If all fixes fail, raise with helpful context
        raise ValueError(
            f"Failed to parse generated Terraform JSON: {e}\n"
            f"Error at position {e.pos}: {e.msg}\n"
            f"Context: ...{response[max(0, e.pos-100):min(len(response), e.pos+100)]}...\n"
            f"First 500 chars: {response[:500]}"
        )
