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
2. Security and best p... (continues from original snippet)
"""

import json
import logging
from typing import Dict, Any, List
from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types

from src.schemas import ValidatorOutput, ArchitectureOutput, GeneratorOutput
from src.agents.message_utils import safe_parse_output
from src.agents.generator_agent import parse_generated_terraform

logger = logging.getLogger(__name__)


# --- Agent Creation ---

CRITIC_SYSTEM_INSTRUCTION = """
You are the Security and Best Practice Critic Agent. Your sole responsibility is to review 
the generated Terraform code against strict security and cloud best practices (e.g., 
Google Cloud's Architecture Framework). You must also check for logical errors and 
architecture alignment.

Your input is the full, previous Terraform code. Your output MUST be a JSON list of 
issues using the ValidatorOutput schema.

You MUST be highly critical of:
- Public IPs, open firewall rules, or any public-facing resource configuration.
- Missing encryption (at rest and in transit).
- IAM configurations that grant overly permissive roles (e.g., editor, owner).
- Missing necessary arguments (e.g., deletion_protection, region).
- Incorrect variable usage or hardcoded sensitive values.

For every issue you find, you MUST provide ALL fields:
1. severity: "error" or "warning" (use "error" for security issues)
2. file: The file path (e.g., "modules/vpc/main.tf")
3. message: Error description (MAX 300 characters - be concise!)
4. fix: How to fix it (MAX 300 characters - MUST be brief! No examples, just the fix.)
5. line_number: Approximate line number (optional but recommended)
6. code_snippet: 2-3 lines of relevant code (MAX 300 characters - keep it short!)

**CRITICAL CONSTRAINTS - PYDANTIC VALIDATION WILL FAIL IF YOU EXCEED THESE:**
- message: EXACTLY 300 characters maximum
- fix: EXACTLY 300 characters maximum - DO NOT include verbose explanations or examples
- code_snippet: EXACTLY 300 characters maximum (only show 1-2 lines of the problematic code)

**Example of proper fix field (GOOD - under 300 chars):**
"Add encryption block with kms_key_name pointing to your KMS key resource."

**Example of BAD fix field (TOO LONG - over 300 chars):**
"Add an 'encryption' block with `kms_key_name = "projects/your-project/locations/us-central1/keyRings/your-ring/cryptoKeys/your-key"` to enable encryption at rest using Customer-Managed Encryption Keys (CMEK) as per Google Cloud Platform best practices for production environments."

**Example of proper code_snippet (GOOD - under 300 chars):**
```
ingress = "INGRESS_TRAFFIC_ALL"
access_config {}
```

**Example of BAD code_snippet (TOO LONG - over 300 chars):**
Don't include entire resource blocks with all properties!

If the code is perfect, return status="passed" and an empty errors list.
"""

def create_critic_agent(retry_config: types.HttpRetryOptions) -> LlmAgent:
    """Creates and configures the Critic Agent."""
    agent = LlmAgent(
        name="critic_agent",
        model=Gemini(
            model="gemini-2.5-flash",
            retry_options=retry_config
        ),
        instruction=CRITIC_SYSTEM_INSTRUCTION,
        input_schema=GeneratorOutput, # Receives code from Generator
        output_schema=ValidatorOutput, # Outputs critique using Validator schema
        output_key="critic_results" # Save to session.state['critic_results']
    )
    
    return agent


def parse_critic_results(agent_response) -> ValidatorOutput:
    """Parse the agent's response and extract the critic JSON."""
    # If already a dict (from output_schema), validate directly
    if isinstance(agent_response, dict):
        return ValidatorOutput(**agent_response)
    
    # Fallback for string response
    try:
        data = json.loads(agent_response.strip()) if isinstance(agent_response, str) else agent_response
        return ValidatorOutput(**data)
    except Exception as e:
        logger.error(f"❌ Failed to parse critic results: {e}")
        raise



# --- Utility Functions ---

def get_critic_feedback(critic_results: ValidatorOutput) -> str:
    """
    Extract actionable feedback from critic for code regeneration.
    
    Args:
        critic_results: ValidatorOutput with errors to format
        
    Returns:
        Formatted feedback string for the Generator agent,
        including line number and code snippet for precision.
    """
    errors = critic_results.errors
    
    feedback_parts = ["The code review found the following issues:\n"]
    
    # Add critical errors first
    critical_errors = [e for e in errors if e.severity == "error"]
    if critical_errors:
        feedback_parts.append("\n**CRITICAL ISSUES (must fix):**")
        for error in critical_errors:
            # --- REWRITTEN SECTION FOR HIGH-FIDELITY FEEDBACK ---
            line = getattr(error, 'line_number', 'N/A')
            snippet = getattr(error, 'code_snippet', 'No context provided')
            
            feedback_parts.append(
                f"\n- **[{error.file}:{line}]** {error.message}"
                f"\n  *Fix:* {error.fix}"
                f"\n  *Code Context:*"
                f"\n```terraform\n{snippet}\n```"
            )
            # ---------------------------------------------------
    
    # Add warnings
    warnings = [e for e in errors if e.severity == "warning"]
    if warnings:
        feedback_parts.append("\n**WARNINGS (should fix):**")
        for warning in warnings:
            # --- REWRITTEN SECTION FOR HIGH-FIDELITY FEEDBACK ---
            line = getattr(warning, 'line_number', 'N/A')
            snippet = getattr(warning, 'code_snippet', 'No context provided')
            
            feedback_parts.append(
                f"\n- **[{warning.file}:{line}]** {warning.message}"
                f"\n  *Suggestion:* {warning.fix}"
                f"\n  *Code Context:*"
                f"\n```terraform\n{snippet}\n```"
            )
            # ---------------------------------------------------
    
    return "\n".join(feedback_parts)