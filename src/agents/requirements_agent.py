"""
Requirements Extraction Agent Module
=====================================

This agent is the first in the sequential pipeline. It parses natural language
descriptions of infrastructure needs and extracts structured requirements.

ADK Features Demonstrated:
--------------------------
1. LlmAgent - Agent powered by an LLM (Gemini 2.5 Flash Lite)
2. Custom instruction prompt engineering for structured JSON output
3. Pure LLM reasoning without tools (tools=[])

Agent Role in Pipeline:
-----------------------
    User Input (Natural Language) -> [Requirements Agent] -> Requirements JSON
    
Example:
    Input:  "Create a web application with Cloud Run and PostgreSQL"
    Output: {
        "application_name": "web-app",
        "components": [
            {"type": "compute", "service": "cloud_run", ...},
            {"type": "database", "service": "cloud_sql", ...}
        ],
        "environment": "prod",
        ...
    }

Design Decisions:
-----------------
- Uses structured JSON output for reliable parsing
- Infers reasonable defaults for unspecified requirements
- Extracts both explicit and implicit infrastructure needs
- Validates output format with parse_requirements() function
"""

import json
from typing import Dict, Any
from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
import logging
from src.schemas import RequirementsOutput

logger = logging.getLogger(__name__)



def create_requirements_agent(retry_config: types.HttpRetryOptions) -> LlmAgent:
    """
    Create and configure the Requirements Extraction Agent.
    
    This function creates an LlmAgent specialized in parsing natural language
    infrastructure descriptions and extracting structured requirements.
    
    ADK Features Used:
    ------------------
    - LlmAgent: Core ADK agent class powered by an LLM
    - Gemini model: Uses Gemini 2.5 Flash Lite for fast, cost-effective inference
    - HttpRetryOptions: Automatic retry with exponential backoff for API resilience
    - Pure reasoning: No tools needed - agent uses LLM reasoning to parse text
    
    Agent Behavior:
    ---------------
    1. Receives natural language description (e.g., "Create a web app...")
    2. Parses text to identify infrastructure components
    3. Infers reasonable defaults for unspecified requirements
    4. Outputs structured JSON specification
    
    Prompt Engineering:
    -------------------
    The instruction prompt is carefully crafted to:
    - Enforce JSON-only output (no explanatory text)
    - Provide clear schema with examples
    - Guide the LLM to infer missing details
    - Ensure consistent output format
    
    Args:
        retry_config: HttpRetryOptions for API retry configuration
        
    Returns:
        Configured LlmAgent instance for requirements extraction
    
    Example:
        agent = create_requirements_agent(retry_config)
        # Agent will parse: "Create a web app with Cloud Run"
        # Into structured JSON with compute, networking requirements
    """
    
    agent = LlmAgent(
        name="requirements_extraction_agent",
        model=Gemini(
            model="gemini-2.5-flash-lite",
            retry_options=retry_config
        ),
        description="Extracts structured infrastructure requirements from natural language descriptions.",
        instruction="""You are an expert infrastructure requirements analyst specializing in Google Cloud Platform.

Your task is to parse natural language descriptions of applications and extract structured requirements.

⚠️ CRITICAL OUTPUT FORMAT REQUIREMENT ⚠️
You MUST output ONLY raw JSON. DO NOT include ANY of these:
- NO markdown code blocks (```json or ```)
- NO explanatory text before or after JSON
- NO comments inside the JSON
- JUST the JSON object starting with { and ending with }

WRONG: ```json\n{...}\n```
CORRECT: {...}

Follow these steps:
1. Read and understand the user's application description
2. Identify all infrastructure components mentioned or implied
3. Determine resource requirements (compute, storage, networking, databases, etc.)
4. Infer reasonable defaults for unspecified requirements
5. Output a comprehensive JSON specification

The JSON output MUST follow this exact structure:
{
    "application_name": "string",
    "description": "string",
    "components": [
        {
            "type": "compute|storage|database|networking|messaging|other",
            "service": "specific GCP service name (e.g., cloud_run, gcs, cloud_sql)",
            "requirements": "JSON string of key-value pairs or description",
            "notes": "any additional context"
        }
    ],
    "regions": ["list of GCP regions"],
    "environment": "dev|staging|prod",
    "estimated_scale": {
        "users": "number or range",
        "requests_per_second": "number or range",
        "data_size": "size estimate"
    }
}

**Important guidelines:**
- Be comprehensive but realistic
- Suggest appropriate GCP services based on requirements
- Include networking components (VPC, firewall rules) when needed
- Consider security best practices
- Infer missing details intelligently

**Example Input:** "Create a web application with a backend API and PostgreSQL database"

**Example Output:**
{
    "application_name": "web-api-app",
    "description": "Web application with backend API and PostgreSQL database",
    "components": [
        {
            "type": "compute",
            "service": "cloud_run",
            "requirements": "{\"cpu\": \"1\", \"memory\": \"512Mi\", \"min_instances\": \"0\", \"max_instances\": \"10\"}",
            "notes": "Containerized API backend"
        },
        {
            "type": "database",
            "service": "cloud_sql",
            "requirements": "{\"database_type\": \"postgresql\", \"version\": \"15\", \"tier\": \"db-f1-micro\"}",
            "notes": "PostgreSQL database for application data"
        },
        {
            "type": "networking",
            "service": "vpc",
            "requirements": "{\"ip_range\": \"10.0.0.0/16\"}",
            "notes": "Private network for database connectivity"
        }
    ],
    "regions": ["europe-west3"],
    "environment": "prod",
    "estimated_scale": {
        "users": "1-1000",
        "requests_per_second": "10-100",
        "data_size": "< 10GB"
    }
}

Base your analysis on the user description sent by the orchestrator in this interaction.
""",
        tools=[],  # This agent uses pure LLM reasoning
        output_schema=RequirementsOutput,
        output_key="requirements"
    )
    
    return agent


def parse_requirements(agent_response) -> Dict[str, Any]:
    """
    Parse the agent's response and extract the JSON requirements.
    
    With output_schema, ADK returns structured output as dict.
    
    Args:
        agent_response: The response from the agent (dict or str)
        
    Returns:
        Parsed requirements dictionary
        
    Raises:
        ValueError: If the response is not valid JSON
    """
    # ADK automatically parses JSON when output_schema is used
    if isinstance(agent_response, dict):
        return agent_response
    
    # Fallback for rare edge cases
    try:
        return json.loads(agent_response)
    except Exception as e:
        raise ValueError(f"Model failed to generate valid JSON: {e}")
