"""
Terraform Generator Agents Package
====================================

This package contains six specialized agents that form the multi-agent
pipeline for generating GCP Terraform infrastructure from natural language.

Agent Pipeline:
---------------
    User Input -> Requirements -> Architecture -> Generator <-> Critic -> Validator -> Documentation
                                                     ↑__________feedback loop__________↓

Agents:
-------
1. requirements_agent.py
   - Parses natural language descriptions
   - Extracts structured requirements (compute, storage, networking)
   - Outputs JSON specification

2. architecture_agent.py
   - Receives requirements JSON
   - Designs GCP service topology
   - Determines Terraform module structure
   - Plans resource dependencies

3. generator_agent.py
   - Generates complete Terraform code
   - Creates modular structure (modules/ + environments/)
   - Participates in validation loop with shared session

4. critic_agent.py (LLM-only review)
   - Reviews code for security, best practices, logical correctness
   - Pure LLM reasoning - no tools
   - First validation gate before CLI validation

5. validator_agent.py (CLI validation)
   - Runs terraform fmt and terraform validate
   - Uses ADK custom tools for real CLI integration
   - Second validation gate after Critic approves

6. documentation_agent.py
   - Creates README.md with architecture overview
   - Generates deployment instructions
   - Documents configuration variables

ADK Features Demonstrated:
--------------------------
- LlmAgent: All agents powered by Gemini 2.5 Flash Lite
- Sequential pattern: Agents pass structured data to next agent
- Loop pattern: Generator-Critic-Validator feedback cycle
- Session memory: Shared session for iterative learning
- Custom Tools: Terraform CLI integration on Validator Agent
"""

__version__ = "0.1.0"

# Import agent creation functions for convenient access
from .requirements_agent import create_requirements_agent, parse_requirements
from .architecture_agent import create_architecture_agent, parse_architecture
from .generator_agent import create_generator_agent, parse_generated_terraform
from .critic_agent import (
    create_critic_agent,
    parse_critic_results,
    should_continue_to_validator,
    get_critic_feedback
)
from .validator_agent import (
    create_validator_agent,
    parse_validation_results,
    should_regenerate,
    get_feedback_for_regeneration
)
from .documentation_agent import (
    create_documentation_agent,
    parse_documentation,
    save_documentation_to_files
)

__all__ = [
    # Requirements Agent
    "create_requirements_agent",
    "parse_requirements",
    # Architecture Agent
    "create_architecture_agent",
    "parse_architecture",
    # Generator Agent
    "create_generator_agent",
    "parse_generated_terraform",
    # Critic Agent (LLM-only review)
    "create_critic_agent",
    "parse_critic_results",
    "should_continue_to_validator",
    "get_critic_feedback",
    # Validator Agent (CLI validation)
    "create_validator_agent",
    "parse_validation_results",
    "should_regenerate",
    "get_feedback_for_regeneration",
    # Documentation Agent
    "create_documentation_agent",
    "parse_documentation",
    "save_documentation_to_files",
]
