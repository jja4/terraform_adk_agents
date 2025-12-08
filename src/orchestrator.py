"""
Orchestrator Module - Sequential Workflow Runner
================================================

This module implements the central orchestration logic for the TerraformAI
multi-agent system using ADK’s workflow agents.  

ADK Features Demonstrated:
--------------------------
1. MULTI-AGENT SYSTEM: Requirements, Architecture, Generator, Critic, Validator, Documentation agents
2. ISOLATED SESSIONS: Three distinct sessions prevent context bloat
3. MANUAL ORCHESTRATION: Custom validation loop with precise control
4. STATE MANAGEMENT: Results passed between sessions, not conversation history
5. OBSERVABILITY: Structured logging around workflow execution

Architecture:
-------------
    User Input -> [SESSION_PLANNING] Requirements Agent -> Architecture Agent ->
    STATE INJECTION: architecture/requirements -> SESSION_CODING ->
    [SESSION_CODING] Generator <-> Critic <-> Validator (loop with feedback) ->
    STATE INJECTION: final code -> SESSION_DOCS ->
    [SESSION_DOCS] Documentation Agent -> Output

Usage:
------
    from src.orchestrator import TerraformGeneratorOrchestrator

    orchestrator = TerraformGeneratorOrchestrator(output_dir="./output")
    result = await orchestrator.run("Create a web app with Cloud Run and PostgreSQL")
"""

import json
import os
import asyncio
import logging
from typing import AsyncGenerator, Dict, Any, Optional

from dotenv import load_dotenv
from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions
from google.adk.runners import Runner
from google.genai import types

# Suppress ADK noise
logging.getLogger('google.adk').setLevel(logging.ERROR)
logger = logging.getLogger(__name__)

load_dotenv()

from src.agents.requirements_agent import create_requirements_agent, parse_requirements
from src.agents.architecture_agent import create_architecture_agent, parse_architecture
from src.agents.generator_agent import create_generator_agent, parse_generated_terraform
from src.agents.critic_agent import (
    create_critic_agent,
    parse_critic_results,
)
from src.agents.validator_agent import (
    create_validator_agent,
    parse_validation_results,
)
from src.agents.documentation_agent import (
    create_documentation_agent,
    parse_documentation,
    save_documentation_to_files,
)
from src.agents.message_utils import safe_parse_output
from src.schemas import ValidatorOutput

# Isolated sessions for distinct workflow stages
SESSION_PLANNING = "planning_session"    # Requirements + Architecture
SESSION_CODING = "coding_session"        # Generator + Critic + Validator loop
SESSION_DOCS = "docs_session"            # Documentation (only needs final code)


class TerraformOrchestrator:
    """Orchestrates the Terraform workflow using ADK Sequential/Loop agents."""

    def __init__(
        self,
        output_dir: str = "./output",
        max_validation_iterations: int = 20,
        max_stagnant_iterations: int = 2,
    ):
        self.output_dir = output_dir
        self.max_validation_iterations = max_validation_iterations
        self.max_stagnant_iterations = max_stagnant_iterations

        os.makedirs(output_dir, exist_ok=True)

        # Retry config for API resilience
        self.retry_config = types.HttpRetryOptions(
            attempts=3,
            exp_base=2,
            initial_delay=10,
            http_status_codes=[429, 500, 503, 504],
        )

        self.requirements_agent = create_requirements_agent(self.retry_config)
        self.architecture_agent = create_architecture_agent(self.retry_config)
        self.generator_agent = create_generator_agent(self.retry_config)
        self.critic_agent = create_critic_agent(self.retry_config)
        self.validator_agent = create_validator_agent(self.retry_config)
        self.documentation_agent = create_documentation_agent(self.retry_config)

        from google.adk.sessions import InMemorySessionService

        self.session_service = InMemorySessionService()

        logger.info("Initialized orchestrator with isolated sessions")

    async def _initialize_sessions(self) -> None:
        """Create isolated sessions for each workflow stage."""
        user_id = "user"
        app_name = "agents"
        for session_id in [SESSION_PLANNING, SESSION_CODING, SESSION_DOCS]:
            try:
                session = await self.session_service.create_session(
                    app_name=app_name,
                    user_id=user_id,
                    session_id=session_id,
                )
                # Ensure state dict exists
                if not hasattr(session, 'state') or session.state is None:
                    session.state = {}
            except Exception as e:
                # Session might already exist, get it and ensure state exists
                session = await self.session_service.get_session(
                    app_name=app_name,
                    user_id=user_id,
                    session_id=session_id,
                )
                if session and (not hasattr(session, 'state') or session.state is None):
                    session.state = {}

    async def run(self, user_input: str) -> Dict[str, Any]:
        await self._initialize_sessions()

        print()
        print("=" * 80)
        print("TERRAFORM GENERATOR MULTI-AGENT SYSTEM")
        print("=" * 80)
        print(f"User Input: {user_input[:80]}...")
        print()

        # --- PHASE 1: PLANNING ---
        # Run requirements and architecture in SESSION_PLANNING
        session_planning = await self._run_initial_workflow(user_input)
        
        # --- PHASE 2: HAND-OFF ---
        # Extract planning artifacts from SESSION_PLANNING
        architecture = session_planning.state.get("architecture")
        requirements = session_planning.state.get("requirements")
        
        if not architecture:
            raise RuntimeError("Architecture not found in planning session")
        
        # Inject artifacts into SESSION_CODING (clean context window)
        session_coding = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_CODING,
        )
        session_coding.state["architecture"] = architecture
        session_coding.state["requirements"] = requirements
        
        print("🔄 STATE INJECTION: Planning artifacts → Coding session")
        print(f"   Architecture: ✓")
        print(f"   Requirements: ✓")
        print()
        
        # Create initial context message for generator
        initial_context = f"""You are implementing the following Terraform architecture.

            ARCHITECTURE SPECIFICATION:
            {json.dumps(architecture, indent=2)}

            Generate the complete Terraform code following this architecture."""
        
        # --- PHASE 3: CODING LOOP ---
        # Run validation loop in SESSION_CODING with injected context
        loop_iterations, loop_reason = await self._run_validation_loop(SESSION_CODING, initial_context)
        
        # --- PHASE 4: DOCUMENTATION ---
        # Run documentation in SESSION_DOCS
        await self._run_documentation()
        
        # Get final session states
        session_coding = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_CODING,
        )
        session_docs = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_DOCS,
        )
        
        # Merge results from coding and docs sessions
        final_session = session_coding
        final_session.state['documentation'] = session_docs.state.get('documentation')
        final_session.state['requirements'] = requirements
        final_session.state['architecture'] = architecture
        
        # Get final outputs
        outputs = self._parse_session_outputs(final_session)

        validated_code = outputs["terraform_code"]
        validation_results = outputs["validation_results"]
        documentation = outputs["documentation"]

        self._save_terraform_files(validated_code)
        saved_docs = save_documentation_to_files(documentation, self.output_dir)

        module_count = len(validated_code.get("modules", []))
        env_count = len(validated_code.get("environments", []))

        print()
        print("-" * 80)
        print("🎉 GENERATION COMPLETE")
        print("-" * 80)
        print(f"📁 Output directory: {self.output_dir}")
        print(f"   - Terraform modules: {module_count}")
        print(f"   - Terraform environments: {env_count}")
        print(f"   - Documentation files: {len(saved_docs)}")
        print(f"   - Validation iterations: {loop_iterations}")
        print(f"   - Exit reason: {loop_reason}")
        print()

        return {
            "requirements": outputs["requirements"],
            "architecture": outputs["architecture"],
            "terraform_code": validated_code,
            "validation_results": validation_results,
            "documentation": documentation,
            "output_dir": self.output_dir,
            "loop_iterations": loop_iterations,
            "loop_reason": loop_reason,
        }

    async def _run_initial_workflow(self, user_input: str):
        """Run requirements and architecture agents in SESSION_PLANNING."""
        from google.adk.runners import Runner
        
        query_content = types.Content(
            role="user",
            parts=[types.Part(text=user_input)],
        )
        
        # Create individual runners for requirements and architecture
        requirements_runner = Runner(agent=self.requirements_agent, app_name="agents", session_service=self.session_service)
        architecture_runner = Runner(agent=self.architecture_agent, app_name="agents", session_service=self.session_service)
        
        # Run requirements agent in SESSION_PLANNING
        async for event in requirements_runner.run_async(
            user_id="user",
            session_id=SESSION_PLANNING,
            new_message=query_content,
        ):
            pass
        
        session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_PLANNING,
        )
        
        req = session.state.get("requirements")
        if req:
            try:
                parsed = parse_requirements(req)
                print("-" * 80)
                print("STEP 1: Requirements Extraction")
                print("-" * 80)
                print(f"✅ Requirements extracted: {parsed.get('application_name', 'N/A')}")
                print(f"   Components: {len(parsed.get('components', []))}")
                print(f"   Description: {parsed.get('description', '')}")
                print()
            except Exception:
                print("-" * 80)
                print("STEP 1: Requirements Extraction")
                print("-" * 80)
                print("✅ Requirements extracted")
                print()
        
        # Run architecture agent in SESSION_PLANNING - provide an empty message to trigger it
        arch_message = types.Content(
            role="user",
            parts=[types.Part(text="")],
        )
        async for event in architecture_runner.run_async(
            user_id="user",
            session_id=SESSION_PLANNING,
            new_message=arch_message,
        ):
            pass
        
        session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_PLANNING,
        )
        
        arch = session.state.get("architecture")
        if arch:
            try:
                parsed = parse_architecture(arch)
                print("-" * 80)
                print("STEP 2: Architecture Design")
                print("-" * 80)
                print(f"✅ Architecture designed: {parsed.get('architecture_name', 'N/A')}")
                print(f"   Modules: {len(parsed.get('modules', []))}")
                print()
            except Exception:
                print("-" * 80)
                print("STEP 2: Architecture Design")
                print("-" * 80)
                print("✅ Architecture designed")
                print()
        
        return session

    async def _run_validation_loop(self, session_id: str, initial_context: str) -> tuple[int, str]:
        """
        Runs the loop with EXPLICIT feedback passing to prevent stagnation.
        """
        print("-" * 80)
        print("STEP 3: Validation Loop")
        print("-" * 80)

        # The message we send to the generator. 
        # Starts with the architecture, updates with errors on failure.
        current_feedback_message = (
            f"Generate the Terraform code based on this architecture:\n{initial_context}"
        )

        from google.adk.runners import Runner
        
        # All runners use the CODING session
        generator_runner = Runner(agent=self.generator_agent, app_name="agents", session_service=self.session_service)
        critic_runner = Runner(agent=self.critic_agent, app_name="agents", session_service=self.session_service)
        validator_runner = Runner(agent=self.validator_agent, app_name="agents", session_service=self.session_service)

        for iteration in range(1, self.max_validation_iterations + 1):
            print(f"\n🔄 Iteration {iteration}/{self.max_validation_iterations}")

            # 1. RUN GENERATOR
            # We explicitly pass the feedback (or initial arch) as the user message
            print(f"   Drafting code... (Input: {len(current_feedback_message)} chars)")
            gen_msg = types.Content(role="user", parts=[types.Part(text=current_feedback_message)])
            async for _ in generator_runner.run_async(user_id="user", session_id=session_id, new_message=gen_msg): pass

            # 2. RUN CRITIC
            # Critic looks at the state (which generator just updated), so we trigger it with a generic prompt
            print("   Reviewing code...")
            critic_msg = types.Content(role="user", parts=[types.Part(text="Review the latest code generated.")])
            async for _ in critic_runner.run_async(user_id="user", session_id=session_id, new_message=critic_msg): pass
            
            # Check Critic Results
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
            critic_results = safe_parse_output(session.state.get("critic_results"), parse_critic_results)

            if critic_results and critic_results.validation_status == "failed":
                print(f"   ❌ Critic Rejected: {critic_results.summary}")
                # CRITICAL FIX: Get the text feedback and set it for the next generator run
                from src.agents.critic_agent import get_critic_feedback
                current_feedback_message = get_critic_feedback(critic_results)
                continue # Loop back to Generator

            # 3. RUN VALIDATOR (Only if Critic passed)
            print("   Running Terraform Validator...")
            val_msg = types.Content(role="user", parts=[types.Part(text="Run validation tools on the code.")])
            async for _ in validator_runner.run_async(user_id="user", session_id=session_id, new_message=val_msg): pass

            # Check Validator Results
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=session_id)
            validator_results = safe_parse_output(session.state.get("validator_results"), parse_validation_results)

            if validator_results and validator_results.validation_status == "failed":
                print(f"   ❌ Validator Failed: {validator_results.summary}")
                # CRITICAL FIX: Get text feedback for next run
                from src.agents.validator_agent import get_feedback_for_regeneration
                current_feedback_message = get_feedback_for_regeneration(validator_results)
                continue # Loop back to Generator

            # If we get here, everything passed
            return iteration, "validation_success"

        return self.max_validation_iterations, "max_iterations"

    async def _run_documentation(self):
        """Run the documentation agent in SESSION_DOCS (isolated, only needs final code)."""
        from google.adk.runners import Runner
        
        # Transfer only final results from SESSION_CODING to SESSION_DOCS
        session_coding = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_CODING,
        )
        session_docs = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=SESSION_DOCS,
        )
        # Copy only what's needed: final code and architecture (no conversation history)
        session_docs.state['terraform_code'] = session_coding.state.get('terraform_code')
        session_docs.state['architecture'] = session_coding.state.get('architecture')
        session_docs.state['requirements'] = session_coding.state.get('requirements')
        
        print("🔄 STATE INJECTION: Final code artifacts → Docs session")
        print(f"   Terraform code: ✓")
        print(f"   Architecture: ✓")
        print(f"   Requirements: ✓")
        print()
        
        doc_runner = Runner(agent=self.documentation_agent, app_name="agents", session_service=self.session_service)
        
        print("-" * 80)
        print("STEP 4: Documentation Generation")
        print("-" * 80)
        print(f"Session: {SESSION_DOCS} (isolated, only final code)")
        
        doc_message = types.Content(
            role="user",
            parts=[types.Part(text="")],
        )
        async for event in doc_runner.run_async(
            user_id="user",
            session_id=SESSION_DOCS,
            new_message=doc_message,
        ):
            pass
        
        print("✅ Documentation generated")
        print()

    def _parse_session_outputs(self, session) -> Dict[str, Any]:
        state = session.state
        if not state:
            raise RuntimeError("Workflow session state is empty")

        def require(key: str):
            value = state.get(key)
            if value is None:
                raise RuntimeError(f"Workflow session missing '{key}' output")
            return value

        return {
            "requirements": safe_parse_output(require("requirements"), parse_requirements),
            "architecture": safe_parse_output(require("architecture"), parse_architecture),
            "terraform_code": safe_parse_output(require("terraform_code"), parse_generated_terraform),
            "critic_results": safe_parse_output(
                state.get("critic_results"), parse_critic_results
            ),
            "validation_results": safe_parse_output(state.get("validator_results"), parse_validation_results),
            "documentation": safe_parse_output(require("documentation"), parse_documentation),
        }

    def _save_terraform_files(self, terraform_code: Dict[str, Any]) -> None:
        for module in terraform_code.get("modules", []):
            module_name = module.get("module_name", "unknown")
            module_path = os.path.join(self.output_dir, "modules", module_name)
            os.makedirs(module_path, exist_ok=True)
            for file_info in module.get("files", []):
                filename = file_info.get("filename", "unknown.tf")
                content = file_info.get("content", "")
                filepath = os.path.join(module_path, filename)
                with open(filepath, "w") as f:
                    f.write(content)

        environments = terraform_code.get("environments", [])
        for env_bundle in environments:
            env_name = env_bundle.get("environment_name", "environment")
            env_config = env_bundle.get("configuration", {})
            env_path = os.path.join(self.output_dir, "environments", env_name)
            os.makedirs(env_path, exist_ok=True)
            file_mappings = {
                "main_tf": "main.tf",
                "variables_tf": "variables.tf",
                "outputs_tf": "outputs.tf",
                "provider_tf": "provider.tf",
                "terraform_tfvars_example": "terraform.tfvars.example",
            }
            for key, filename in file_mappings.items():
                if key in env_config:
                    filepath = os.path.join(env_path, filename)
                    with open(filepath, "w") as f:
                        f.write(env_config[key])

        for file_info in terraform_code.get("files", []):
            filename = file_info.get("filename", "unknown.tf")
            content = file_info.get("content", "")
            filepath = os.path.join(self.output_dir, filename)
            with open(filepath, "w") as f:
                f.write(content)

        if "provider_file" in terraform_code:
            provider = terraform_code["provider_file"]
            path = os.path.join(self.output_dir, provider.get("filename", "provider.tf"))
            with open(path, "w") as f:
                f.write(provider.get("content", ""))

        if "variables_file" in terraform_code:
            variables = terraform_code["variables_file"]
            path = os.path.join(self.output_dir, variables.get("filename", "variables.tf"))
            with open(path, "w") as f:
                f.write(variables.get("content", ""))

        if "outputs_file" in terraform_code:
            outputs = terraform_code["outputs_file"]
            path = os.path.join(self.output_dir, outputs.get("filename", "outputs.tf"))
            with open(path, "w") as f:
                f.write(outputs.get("content", ""))


async def main(user_input: str, output_dir: str = "./output") -> Dict[str, Any]:
    orchestrator = TerraformOrchestrator(output_dir=output_dir)
    return await orchestrator.run(user_input)


if __name__ == "__main__":
    sample_input = """
    Create a web application with the following components:
    - Cloud Run service for the backend API
    - Cloud SQL PostgreSQL database for application data
    - Cloud Storage bucket for user uploads
    - VPC network for secure connectivity
    - IAM service account with least privilege access
    The application should be production-ready with proper security and monitoring.
    """
    asyncio.run(main(sample_input))
