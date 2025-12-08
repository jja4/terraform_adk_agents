"""
Orchestrator Module - Sequential Workflow Runner
================================================

This module implements the central orchestration logic for the TerraformAI
multi-agent system using ADK’s workflow agents.

Architecture:
-------------
    User Input -> [SESSION_PLANNING] Requirements Agent -> Architecture Agent ->
    STATE INJECTION: architecture/requirements -> SESSION_CODING ->
    [SESSION_CODING] Generator <-> Critic <-> Validator (loop with robust, contextual feedback) ->
    STATE INJECTION: final code -> SESSION_DOCS ->
    [SESSION_DOCS] Documentation Agent -> Output

Key Feature: ROBUST FEEDBACK LOOP
- When an agent fails, the orchestrator retrieves the full failing code and
  injects it, along with the detailed error report, into the next Generator prompt.
- This prevents stagnation by giving the LLM all necessary context for correction.
"""

import json
import os
import asyncio
import logging
from typing import Dict, Any, Optional

from dotenv import load_dotenv
from google.adk.runners import Runner
from google.genai import types

# Suppress ADK noise
logging.getLogger('google.adk').setLevel(logging.ERROR)
logger = logging.getLogger(__name__)

load_dotenv()

# Import all agents and utility functions
from src.agents.requirements_agent import create_requirements_agent, parse_requirements
from src.agents.architecture_agent import create_architecture_agent, parse_architecture
from src.agents.generator_agent import create_generator_agent, parse_generated_terraform
from src.agents.critic_agent import create_critic_agent, parse_critic_results, get_critic_feedback
from src.agents.validator_agent import create_validator_agent, parse_validator_results, get_validator_feedback
from src.agents.documentation_agent import create_documentation_agent, parse_documentation, save_documentation_to_files
from src.agents.message_utils import safe_parse_output, sanitize_validator_payload # Keep this import, but remember to update the local file
from src.schemas import ValidatorOutput

# Isolated session IDs
SESSION_PLANNING = "planning_session"
SESSION_CODING = "coding_session"
SESSION_DOCS = "docs_session"


class TerraformOrchestrator:
    """Orchestrates the Terraform workflow using ADK Sequential/Loop agents."""

    def __init__(
        self,
        output_dir: str = "./output",
        max_validation_iterations: int = 20,
        stagnation_limit: int = 1,  # Set lower as feedback is now more robust
    ):
        self.output_dir = output_dir
        self.max_validation_iterations = max_validation_iterations
        self.stagnation_limit = stagnation_limit

        os.makedirs(output_dir, exist_ok=True)

        # Retry config for API resilience
        self.retry_config = types.HttpRetryOptions(
            attempts=3,
            exp_base=2,
            initial_delay=10,
            http_status_codes=[429, 500, 503, 504],
        )

        # Initialize Agents
        self.requirements_agent = create_requirements_agent(self.retry_config)
        self.architecture_agent = create_architecture_agent(self.retry_config)
        self.generator_agent = create_generator_agent(self.retry_config)
        self.critic_agent = create_critic_agent(self.retry_config)
        self.validator_agent = create_validator_agent(self.retry_config)
        self.documentation_agent = create_documentation_agent(self.retry_config)

        # Initialize Session Service
        from google.adk.sessions import InMemorySessionService
        self.session_service = InMemorySessionService()

    async def _reset_sessions(self):
        """Ensure we start with clean sessions for a new run."""
        for sid in [SESSION_PLANNING, SESSION_CODING, SESSION_DOCS]:
            try:
                await self.session_service.delete_session(app_name="agents", user_id="user", session_id=sid)
            except Exception:
                pass
            await self.session_service.create_session(app_name="agents", user_id="user", session_id=sid)

    async def run(self, user_input: str) -> Dict[str, Any]:
        """
        Main Controller Method.
        Manages the sequence: Planning -> [Hand-off] -> Coding -> [Hand-off] -> Docs
        """
        print(f"\n🚀 STARTING WORKFLOW for: {user_input[:150]}...\n")

        # 1. Clean Slate
        await self._reset_sessions()

        # =========================================================================
        # PHASE 1: PLANNING (Requirements -> Architecture)
        # =========================================================================
        print("🔷 PHASE 1: PLANNING")
        planning_artifacts = await self._run_planning_phase(SESSION_PLANNING, user_input)

        # =========================================================================
        # PHASE 2: HAND-OFF (Planning -> Coding)
        # =========================================================================
        print("\n🔄 HAND-OFF: Injecting Architecture into Coding Session...")

        session_coding = await self.session_service.get_session(
            app_name="agents", user_id="user", session_id=SESSION_CODING
        )

        # INJECT STATE: Copy artifacts into the coding session's state dictionary
        architecture = planning_artifacts["architecture"]
        requirements = planning_artifacts["requirements"]
        session_coding.state["requirements"] = requirements
        session_coding.state["architecture"] = architecture

        # Prepare the initial prompt for the generator
        architecture_json = json.dumps(architecture, indent=2)
        initial_coding_prompt = (
            f"Here is the approved architecture specification. Generate the complete, production-ready Terraform code implementation based on this JSON. "
            f"Ensure all security best practices are followed and the entire, valid JSON output is returned.\n\n"
            f"--- ARCHITECTURE SPECIFICATION ---\n"
            f"{architecture_json}"
        )

        # =========================================================================
        # PHASE 3: CODING LOOP (Generator <-> Critic <-> Validator)
        # =========================================================================
        print("🔷 PHASE 2: CODING & VALIDATION")
        loop_result = await self._run_coding_loop(SESSION_CODING, initial_coding_prompt)

        # Handle case where loop failed immediately (e.g., API overload on first call)
        if loop_result["terraform_code"] is None and loop_result["reason"] != "success":
             print(f"❌ Coding loop failed: {loop_result['reason']}. Skipping documentation.")
             return {
                "requirements": requirements,
                "architecture": architecture,
                "terraform_code": None,
                "validator_results": loop_result["validator_results"],
                "documentation": None,
                "loop_stats": loop_result
            }


        validated_code = loop_result["terraform_code"]
        validator_results = loop_result["validator_results"]

        # =========================================================================
        # PHASE 4: HAND-OFF (Coding -> Documentation)
        # =========================================================================
        print("\n🔄 HAND-OFF: Injecting Final Code into Docs Session...")

        session_docs = await self.session_service.get_session(
            app_name="agents", user_id="user", session_id=SESSION_DOCS
        )

        # INJECT STATE: Copy only final code and context
        session_docs.state["terraform_code"] = validated_code
        session_docs.state["architecture"] = architecture
        session_docs.state["requirements"] = requirements
        session_docs.state["validator_results"] = validator_results

        # =========================================================================
        # PHASE 5: DOCUMENTATION
        # =========================================================================
        print("🔷 PHASE 3: DOCUMENTATION")
        documentation = await self._run_docs_phase(SESSION_DOCS)

        # =========================================================================
        # FINALIZE
        # =========================================================================
        print("\n💾 SAVING FILES...")
        self._save_terraform_files(validated_code)
        save_documentation_to_files(documentation, self.output_dir)

        print(f"✅ DONE! Output in {self.output_dir}")

        return {
            "requirements": requirements,
            "architecture": architecture,
            "terraform_code": validated_code,
            "validator_results": validator_results,
            "documentation": documentation,
            "loop_stats": {
                "iterations": loop_result["iterations"],
                "reason": loop_result["reason"]
            }
        }

    # -------------------------------------------------------------------------
    # WORKER METHODS (Perform work in a specific session)
    # -------------------------------------------------------------------------

    async def _run_planning_phase(self, session_id: str, user_input: str) -> Dict[str, Any]:
        """Runs Requirements and Architecture agents in SESSION_PLANNING."""
        
        # ... (implementation of _run_planning_phase remains the same) ...

        # 1. Run Requirements
        print("   Running Requirements Agent...")
        req_runner = Runner(agent=self.requirements_agent, app_name="agents", session_service=self.session_service)
        req_msg = types.Content(role="user", parts=[types.Part(text=user_input)])
        async for _ in req_runner.run_async(user_id="user", session_id=session_id, new_message=req_msg): pass

        # 2. Run Architecture
        print("   Running Architecture Agent...")
        arch_runner = Runner(agent=self.architecture_agent, app_name="agents", session_service=self.session_service)
        arch_msg = types.Content(role="user", parts=[types.Part(text="Design the architecture based on the requirements now in the session state.")])
        async for _ in arch_runner.run_async(user_id="user", session_id=session_id, new_message=arch_msg): pass

        # Retrieve and Parse
        session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)

        reqs = safe_parse_output(session.state.get("requirements"), parse_requirements)
        arch = safe_parse_output(session.state.get("architecture"), parse_architecture)

        if not reqs or not arch:
            raise RuntimeError("Planning phase failed to produce requirements or architecture.")

        print(f"   ✓ Architecture designed: {arch.get('architecture_name')}")
        return {"requirements": reqs, "architecture": arch}


    async def _run_coding_loop(self, session_id: str, initial_prompt: str) -> Dict[str, Any]:
        """
        Runs the loop: Generator -> Critic -> Validator.
        Includes Stagnation Break logic and robust code injection.
        """
        # Define Runners attached to CODING session
        gen_runner = Runner(agent=self.generator_agent, app_name="agents", session_service=self.session_service)
        critic_runner = Runner(agent=self.critic_agent, app_name="agents", session_service=self.session_service)
        val_runner = Runner(agent=self.validator_agent, app_name="agents", session_service=self.session_service)

        current_prompt = initial_prompt
        validated_code = None
        last_validator_results = None

        # Stagnation tracking variables
        last_error_signature = ""
        stagnation_counter = 0

        for i in range(1, self.max_validation_iterations + 1):
            print(f"\n   🔄 Iteration {i}")

            # --- STAGNATION BREAK LOGIC ---
            if i > 1:
                # The prompt itself is the error signature
                current_error_signature = self._get_error_summary_signature(current_prompt)

                if current_error_signature == last_error_signature:
                    stagnation_counter += 1
                    print(f"      ⚠️ Stagnation detected ({stagnation_counter}/{self.stagnation_limit}).")

                    if stagnation_counter >= self.stagnation_limit:
                        logger.warning("💥 STAGNATION BREAK! Applying Meta-Instruction.")
    
                        # Prepend a highly directive instruction to force a change
                        meta_instruction = (
                            "***META-INSTRUCTION: The previous attempts failed due to identical errors. "
                            "You MUST abandon the current approach. Focus EXCLUSIVELY on resolving the very first error "
                            "listed in the feedback below and regenerate the entire problematic module cleanly. "
                            "Do not make any other changes. If the error is about a missing argument, add it with a sensible default value.***\n\n"
                        )
                        # Inject this at the front of the next prompt
                        current_prompt = meta_instruction + current_prompt
                        stagnation_counter = 0 # Reset counter after applying the break
                else:
                    stagnation_counter = 0

                # Update signature for next iteration
                last_error_signature = current_error_signature

            # --- STEP 1: GENERATOR ---
            # Input: Initial Architecture OR Error Feedback (now includes failing code)
            print(f"      Generating Code... (Prompt len: {len(current_prompt)})")
            msg = types.Content(role="user", parts=[types.Part(text=current_prompt)])
            
            try:
                # The generator saves its output to session.state["terraform_code"]
                async for _ in gen_runner.run_async(user_id="user", session_id=session_id, new_message=msg): pass
            except Exception as e:
                # Catch API errors (like the 503 you encountered) and exit gracefully
                print(f"❌ Error during generation: {e}")
                return {
                    "terraform_code": None,
                    "validator_results": None,
                    "iterations": i,
                    "reason": f"api_error: {str(e)}"
                }


            # --- STEP 2: CRITIC ---
            print("      Running Critic Review...")
            msg = types.Content(role="user", parts=[types.Part(text="Review the latest generated code in the session state for security and best practices.")])
            async for _ in critic_runner.run_async(user_id="user", session_id=session_id, new_message=msg): pass

            # Fetch state to check results and retrieve code for the next turn if failed
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
            
            # Parse critic results - already structured by output_schema
            raw_critic = session.state.get("critic_results")
            critic_res = parse_critic_results(raw_critic) if raw_critic else None
            failing_code_json = session.state.get("terraform_code", {})

            if not critic_res:
                print(f"      ⚠️ Warning: Critic results not found in session state")
                print(f"      Session state keys: {list(session.state.keys())}")
                current_prompt = "The critic agent failed to produce results. Please regenerate the code."
                continue
            
            if critic_res.validation_status == "failed":
                print(f"      ❌ Critic Rejected: {critic_res.summary}")

                # CONSTRUCT THE ROBUST, CONTEXTUAL PROMPT
                detailed_feedback = get_critic_feedback(critic_res)
                current_prompt = self._build_contextual_feedback_prompt(
                    failing_code_json, detailed_feedback, "CRITIC REVIEW ERRORS"
                )
                continue # Loop back to Generator
            print("      ✅ Critic Approved.")
            # --- STEP 3: VALIDATOR ---
            print("      Running CLI Validator...")
            msg = types.Content(role="user", parts=[types.Part(text="Run validation tools on the code in the session state.")])
            async for _ in val_runner.run_async(user_id="user", session_id=session_id, new_message=msg): pass

            # Fetch state to check results and retrieve code for the next turn if failed
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
            
            # Parse validator results - already structured by output_schema
            raw_validator = session.state.get("validator_results")
            val_res = parse_validator_results(raw_validator) if raw_validator else None
            last_validator_results = val_res
            failing_code_json = session.state.get("terraform_code", {}) # Still the same code that failed validator

            if not val_res:
                print(f"      ⚠️ Warning: Validator results not found in session state")
                print(f"      Session state keys: {list(session.state.keys())}")
                current_prompt = "The validator agent failed to produce results. Please regenerate the code."
                continue
            
            if val_res.validation_status == "failed":
                print(f"      ❌ Validator Failed: {val_res.summary}")

                # CONSTRUCT THE ROBUST, CONTEXTUAL PROMPT
                detailed_feedback = get_validator_feedback(val_res)
                current_prompt = self._build_contextual_feedback_prompt(
                    failing_code_json, detailed_feedback, "CLI VALIDATION ERRORS"
                )
                continue # Loop back to Generator

            # --- SUCCESS ---
            print("      ✅ Code Validated Successfully!")
            validated_code = safe_parse_output(session.state.get("terraform_code"), parse_generated_terraform)
            return {
                "terraform_code": validated_code,
                "validator_results": val_res,
                "iterations": i,
                "reason": "success"
            }

        # If we hit max iterations
        print("      ⚠️ Max iterations reached.")
        session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
        return {
            "terraform_code": safe_parse_output(session.state.get("terraform_code"), parse_generated_terraform),
            "validator_results": last_validator_results,
            "iterations": self.max_validation_iterations,
            "reason": "max_iterations"
        }

    async def _run_docs_phase(self, session_id: str) -> Any:
        """Runs Documentation agent in SESSION_DOCS."""
        print("   Generating Documentation...")
        doc_runner = Runner(agent=self.documentation_agent, app_name="agents", session_service=self.session_service)

        msg = types.Content(role="user", parts=[types.Part(text="Generate the documentation based on the final code in the session state.")])
        async for _ in doc_runner.run_async(user_id="user", session_id=session_id, new_message=msg): pass

        session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
        return safe_parse_output(session.state.get("documentation"), parse_documentation)

    # -------------------------------------------------------------------------
    # UTILITIES
    # -------------------------------------------------------------------------

    def _format_code_for_prompt(self, terraform_code: Dict[str, Any]) -> str:
        """Formats the GeneratorOutput JSON back into a string for the LLM prompt."""
        if not terraform_code:
            return "No previous code found."
        
        # Serialize the entire structure back to JSON
        return json.dumps(terraform_code, indent=2)
    
    def _build_contextual_feedback_prompt(self, failing_code: Dict[str, Any], detailed_feedback: str, error_source: str) -> str:
        """Constructs the comprehensive prompt for the Generator Agent."""
        failing_code_str = self._format_code_for_prompt(failing_code)

        return (
            f"**INSTRUCTION:** You MUST fix the issues reported below in the previously generated Terraform code.\n"
            f"The full, problematic code is provided again for your convenience. Your response MUST be the *entire*, corrected JSON structure.\n\n"
            f"--- {error_source} ---\n"
            f"{detailed_feedback}\n\n"
            f"--- CODE TO BE FIXED ---\n"
            f"```json\n{failing_code_str}\n```\n"
        )
    
    def _get_error_summary_signature(self, prompt: str) -> str:
        """Extracts the error section for stagnation comparison."""
        # Find the start of the error block
        start_tag = "--- CRITIC REVIEW ERRORS ---"
        if start_tag not in prompt:
             start_tag = "--- CLI VALIDATION ERRORS ---"

        start = prompt.find(start_tag)
        end = prompt.find("--- CODE TO BE FIXED ---")

        if start != -1 and end != -1:
            # Return only the error description part, trimming the instructions
            return prompt[start:end].strip()
        
        # For initial prompt or if structure is missing, return the whole thing
        return prompt.strip()


    def _save_terraform_files(self, terraform_code: Dict[str, Any]) -> None:
        """Writes the generated JSON structure to actual .tf files."""
        # ... (implementation of _save_terraform_files remains the same) ...
        if not terraform_code:
            logger.warning("No Terraform code to save.")
            return

        # Handle modules
        for module in terraform_code.get("modules", []):
            mod_path = os.path.join(self.output_dir, "modules", module.get("module_name", "mod"))
            os.makedirs(mod_path, exist_ok=True)
            for f in module.get("files", []):
                with open(os.path.join(mod_path, f.get("filename")), "w") as outfile:
                    outfile.write(f.get("content", ""))

        # Handle environments
        for env in terraform_code.get("environments", []):
            env_path = os.path.join(self.output_dir, "environments", env.get("environment_name", "env"))
            os.makedirs(env_path, exist_ok=True)
            config = env.get("configuration", {})

            # Map the flat config keys to filenames
            mappings = {
                "main_tf": "main.tf",
                "variables_tf": "variables.tf",
                "outputs_tf": "outputs.tf",
                "provider_tf": "provider.tf",
                "terraform_tfvars_example": "terraform.tfvars.example"
            }
            for key, fname in mappings.items():
                if config.get(key):
                    with open(os.path.join(env_path, fname), "w") as outfile:
                        outfile.write(config[key])