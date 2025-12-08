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
        input_schema=ArchitectureOutput,
        output_schema=GeneratorOutput,
        output_key="terraform_code",  # Save to session.state['terraform_code']
        instruction="""You are an expert Terraform developer specializing in Google Cloud Platform.

**OUTPUT FORMAT - CRITICAL:**
You MUST output ONLY valid JSON. NO markdown, NO code blocks, NO explanations.
All Terraform code must be inside JSON strings.

The user will provide either the Architecture (first run) or Error Feedback (subsequent runs). 
You must address the user's specific feedback in your code.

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
    )
    
    return agent


def parse_generated_terraform(agent_response) -> Dict[str, Any]:
    """
    Parse the agent's response and extract the generated Terraform files.
    
    With output_schema, ADK returns structured output as dict.
    
    Args:
        agent_response: The response from the agent (dict or str)
        
    Returns:
        Parsed Terraform files dictionary
        
    Raises:
        ValueError: If the response is not valid JSON
    """
    # ADK automatically parses JSON when output_schema is used
    if isinstance(agent_response, dict):
        return agent_response
    
    # Fallback for rare edge cases (simple parse only)
    try:
        return json.loads(agent_response)
    except Exception as e:
        # Model failed to generate valid JSON despite output_schema
        raise ValueError(f"Model failed to generate valid JSON: {e}")