"""
Orchestrator Module - Sequential Workflow Runner
================================================

This module implements the central orchestration logic for the TerraformAI
multi-agent system using ADK’s workflow agents. A `SequentialAgent` drives the
overall pipeline, and a `LoopAgent` handles the Generator → Critic → Validator
feedback loop.

ADK Features Demonstrated:
--------------------------
1. MULTI-AGENT SYSTEM: Requirements, Architecture, Generator, Critic, Validator, Documentation agents
2. WORKFLOW AGENTS: SequentialAgent orchestrates stages; LoopAgent drives validation iterations
3. LOOP EXIT MONITORING: Custom LoopExitAgent watches for convergence or stagnation
4. SESSIONS & MEMORY: InMemorySessionService stores shared state for the entire workflow
5. STATE MANAGEMENT: Output keys feed the downstream agents automatically
6. OBSERVABILITY: Structured logging around workflow execution

Architecture:
-------------
    User Input -> Requirements Agent -> Architecture Agent -> 
    LoopAgent(Generator, Critic, Validator, LoopExitAgent) -> Documentation Agent -> Output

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
from google.adk.agents import BaseAgent, LoopAgent, SequentialAgent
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
from src.agents.loop_exit_agent import LoopExitAgent
from src.agents.message_utils import safe_parse_output
from src.schemas import ValidatorOutput

WORKFLOW_SESSION_ID = "terraform_workflow"


class TerraformGeneratorOrchestrator:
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

        # Simple sequential workflow without loop agent
        self.workflow_agent = SequentialAgent(
            name="terraform_workflow",
            description="Runs requirements, architecture, and documentation in order.",
            sub_agents=[
                self.requirements_agent,
                self.architecture_agent,
                # validation loop handled manually
                self.documentation_agent,
            ],
        )

        from google.adk.sessions import InMemorySessionService

        self.session_service = InMemorySessionService()
        self.workflow_runner = Runner(
            agent=self.workflow_agent,
            app_name="agents",
            session_service=self.session_service,
        )

        logger.info("Initialized sequential orchestrator without loop agent")

    async def _initialize_sessions(self) -> None:
        user_id = "user"
        app_name = "agents"
        try:
            await self.session_service.create_session(
                app_name=app_name,
                user_id=user_id,
                session_id=WORKFLOW_SESSION_ID,
            )
        except Exception:
            pass

    async def run(self, user_input: str) -> Dict[str, Any]:
        await self._initialize_sessions()

        print()
        print("=" * 80)
        print("TERRAFORM GENERATOR MULTI-AGENT SYSTEM")
        print("=" * 80)
        print(f"User Input: {user_input[:80]}...")
        print()

        # Run requirements and architecture first
        session = await self._run_initial_workflow(user_input)
        
        # Run custom validation loop
        loop_iterations, loop_reason = await self._run_validation_loop(session)
        
        # Run documentation
        await self._run_documentation(session)
        
        # Get final session state after all steps
        final_session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
        )
        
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
        """Run requirements and architecture agents."""
        from google.adk.runners import Runner
        
        query_content = types.Content(
            role="user",
            parts=[types.Part(text=user_input)],
        )
        
        # Create individual runners for requirements and architecture
        requirements_runner = Runner(agent=self.requirements_agent, app_name="agents", session_service=self.session_service)
        architecture_runner = Runner(agent=self.architecture_agent, app_name="agents", session_service=self.session_service)
        
        # Run requirements agent
        async for event in requirements_runner.run_async(
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
            new_message=query_content,
        ):
            pass
        
        session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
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
        
        # Run architecture agent - provide an empty message to trigger it
        arch_message = types.Content(
            role="user",
            parts=[types.Part(text="")],
        )
        async for event in architecture_runner.run_async(
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
            new_message=arch_message,
        ):
            pass
        
        session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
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
        
        return await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
        )

    async def _run_validation_loop(self, session) -> tuple[int, str]:
        """
        Run the validation loop: Generator → Critic → (if pass) → Validator
        Returns (iterations, exit_reason)
        """
        print("-" * 80)
        print("STEP 3: Validation Loop")
        print("-" * 80)
        print(f"🔍 VALIDATION LOOP (max {self.max_validation_iterations} iterations)")
        print("   Generator → Critic → Validator (conditional)")
        print()
        
        iteration = 0
        stagnant_count = 0
        last_error_signature = None
        
        from google.adk.runners import Runner
        
        # Create individual runners for each agent
        generator_runner = Runner(agent=self.generator_agent, app_name="agents", session_service=self.session_service)
        critic_runner = Runner(agent=self.critic_agent, app_name="agents", session_service=self.session_service)
        validator_runner = Runner(agent=self.validator_agent, app_name="agents", session_service=self.session_service)
        
        for iteration in range(1, self.max_validation_iterations + 1):
            print(f"🔄 Iteration {iteration}/{self.max_validation_iterations}")
            
            # Run Generator
            gen_message = types.Content(
                role="user",
                parts=[types.Part(text="")],
            )
            async for event in generator_runner.run_async(
                user_id="user",
                session_id=WORKFLOW_SESSION_ID,
                new_message=gen_message,
            ):
                pass  # Just run it, state is updated
            
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=WORKFLOW_SESSION_ID)
            
            # Run Critic
            critic_message = types.Content(
                role="user",
                parts=[types.Part(text="")],
            )
            async for event in critic_runner.run_async(
                user_id="user",
                session_id=WORKFLOW_SESSION_ID,
                new_message=critic_message,
            ):
                pass
            
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=WORKFLOW_SESSION_ID)
            critic_results = safe_parse_output(session.state.get("critic_results"), parse_critic_results)
            
            if critic_results and critic_results.validation_status == "failed":
                # Critic found errors - show them and loop back to generator
                print(f"❌ Critic review failed with {critic_results.error_count} issue(s)")
                for i, err in enumerate(critic_results.errors[:3], 1):
                    print(f"   {i}. [{err.severity.upper()}] {err.file}: {err.message}")
                if len(critic_results.errors) > 3:
                    print(f"   ... and {len(critic_results.errors) - 3} more")
                print()
                
                # Check for stagnation - exact error signature matching
                error_sig = str([(e.file, e.message) for e in critic_results.errors])
                if error_sig == last_error_signature:
                    stagnant_count += 1
                    if stagnant_count >= self.max_stagnant_iterations:
                        print(f"⚠️  Detected stagnation: Same errors repeated {stagnant_count} times")
                        print(f"   Injecting additional context to force different approach...")
                        print()
                        # Inject context to force generator to try something different
                        stagnation_context = f"""
                        IMPORTANT: You have generated similar code {stagnant_count} times with the same errors.
                        The previous approaches are NOT working. You MUST try a completely different solution:
                        - Use different resource configurations
                        - Try alternative GCP services if applicable  
                        - Restructure the module design
                        - Change your approach to fixing these errors
                        
                        Previous errors that keep repeating:
                        {chr(10).join(f"- {e.file}: {e.message}" for e in critic_results.errors[:5])}
                        
                        DO NOT repeat the same solution. Try something fundamentally different.
                        """
                        # Inject context into session state (in-memory, will persist)
                        session = await self.session_service.get_session(
                            app_name="agents", user_id="user", session_id=WORKFLOW_SESSION_ID
                        )
                        if session and session.state:
                            session.state['stagnation_hint'] = stagnation_context
                        stagnant_count = 0  # Reset after intervention
                        continue  # Try again with new context
                else:
                    stagnant_count = 0
                last_error_signature = error_sig
                continue  # Back to generator
            
            print("✅ Critic review passed")
            
            # Run Validator (only if critic passed)
            validator_message = types.Content(
                role="user",
                parts=[types.Part(text="")],
            )
            print("Running validator...")
            validator_error = None
            async for event in validator_runner.run_async(
                user_id="user",
                session_id=WORKFLOW_SESSION_ID,
                new_message=validator_message,
            ):
                # Check for errors in the event stream
                if hasattr(event, 'error') and event.error:
                    validator_error = event.error
                    print(f"⚠️  Validator error: {validator_error}")
            
            if validator_error:
                print(f"❌ Validator agent encountered an error:")
                print(f"   {validator_error}")
                print(f"   Retrying from generator...")
                print()
                continue  # Retry from generator
            
            # Fetch session to ensure validator results are available
            session = await self.session_service.get_session(app_name="agents", user_id="user", session_id=WORKFLOW_SESSION_ID)
            validator_results = safe_parse_output(session.state.get("validator_results"), parse_validation_results)
            
            # Check if validator results exist
            if not validator_results:
                print("⚠️  Warning: Validator results not found in session state")
                print(f"   Session state keys: {list(session.state.keys())}")
                print(f"   This indicates the validator agent failed to save results.")
                print(f"   Continuing to next iteration to retry...")
                print()
                continue  # Retry from generator
            
            # Check validator results
            if validator_results.validation_status == "failed":
                # Validator found errors - show them and loop back to generator
                actual_errors = [e for e in validator_results.errors if e.severity == "error"]
                if actual_errors:
                    print(f"❌ Validator found {len(actual_errors)} error(s)")
                    for i, err in enumerate(actual_errors[:3], 1):
                        print(f"   {i}. [{err.severity.upper()}] {err.file}: {err.message}")
                    if len(actual_errors) > 3:
                        print(f"   ... and {len(actual_errors) - 3} more")
                    print()
                    
                    # Check for stagnation - exact error signature matching
                    error_sig = str([(e.file, e.message) for e in actual_errors])
                    if error_sig == last_error_signature:
                        stagnant_count += 1
                        if stagnant_count >= self.max_stagnant_iterations:
                            print(f"⚠️  Detected stagnation: Same validation errors repeated {stagnant_count} times")
                            print(f"   Injecting additional context to force different approach...")
                            print()
                            # Inject context to force generator to try something different
                            stagnation_context = f"""
                            IMPORTANT: Terraform validation has failed {stagnant_count} times with identical errors.
                            Your previous fixes are NOT working. You MUST try a completely different approach:
                            - Rewrite the resource configurations from scratch
                            - Change module structure or dependencies
                            - Use different Terraform patterns
                            - Consult Terraform documentation for these specific errors
                            
                            Validation errors that keep repeating:
                            {chr(10).join(f"- {e.file}: {e.message}" for e in actual_errors[:5])}
                            
                            DO NOT repeat the same fixes. Try something fundamentally different.
                            """
                            # Inject context into session state (in-memory, will persist)
                            session = await self.session_service.get_session(
                                app_name="agents", user_id="user", session_id=WORKFLOW_SESSION_ID
                            )
                            if session and session.state:
                                session.state['stagnation_hint'] = stagnation_context
                            stagnant_count = 0  # Reset after intervention
                            continue  # Try again with new context
                    else:
                        stagnant_count = 0
                    last_error_signature = error_sig
                    continue  # Back to generator
            
            # Both passed!
            print("✅ Validation PASSED!")
            print()
            return iteration, "validation_success"
        
        # Max iterations reached
        return self.max_validation_iterations, "max_iterations"

    async def _run_documentation(self, session):
        """Run the documentation agent."""
        from google.adk.runners import Runner
        
        doc_runner = Runner(agent=self.documentation_agent, app_name="agents", session_service=self.session_service)
        
        print("-" * 80)
        print("STEP 4: Documentation Generation")
        print("-" * 80)
        
        doc_message = types.Content(
            role="user",
            parts=[types.Part(text="")],
        )
        async for event in doc_runner.run_async(
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
            new_message=doc_message,
        ):
            pass
        
        print("✅ Documentation generated")
        print()

    async def _run_workflow(self, user_input: str):
        """Run the workflow and log progress as events stream in."""
        query_content = types.Content(
            role="user",
            parts=[types.Part(text=user_input)],
        )
        
        # Track which agents have completed for logging
        completed_agents = set()
        current_loop_iteration = 0
        
        async for event in self.workflow_runner.run_async(
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
            new_message=query_content,
        ):
            # Log progress based on event author
            author = getattr(event, "author", None)
            if not author:
                continue
                
            # Get current session state for context
            session = await self.session_service.get_session(
                app_name="agents",
                user_id="user",
                session_id=WORKFLOW_SESSION_ID,
            )
            state = session.state if session else {}
            
            # Log step completion based on agent
            if author == "requirements_extraction_agent" and author not in completed_agents:
                completed_agents.add(author)
                req = state.get("requirements")
                if req:
                    try:
                        parsed = parse_requirements(req)
                        print("-" * 80)
                        print("STEP 1: Requirements Extraction")
                        print("-" * 80)
                        print(f"✅ Requirements extracted: {parsed.get('application_name', 'N/A')}")
                        print(f"   Components: {len(parsed.get('components', []))}")
                        print(f"   Full requirements JSON: {parsed}")
                    except Exception:
                        print("-" * 80)
                        print("STEP 1: Requirements Extraction")
                        print("-" * 80)
                        print("✅ Requirements extracted")
                        print()
                        
            elif author == "architecture_design_agent" and author not in completed_agents:
                completed_agents.add(author)
                arch = state.get("architecture")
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
            
            elif author == "terraform_generator_agent" and "validation_header_printed" not in completed_agents:
                # First time generator runs, print validation loop header
                completed_agents.add("validation_header_printed")
                print("-" * 80)
                print("STEP 3: Validation Loop")
                print("-" * 80)
                print(f"🔍 VALIDATION LOOP (max {self.max_validation_iterations} iterations)")
                print("   🧠 Generator, Critic & Validator share session for memory")
                print()
                
            elif author == "loop_exit_agent":
                # Loop exit agent runs at the end of each iteration
                # Read the iteration counter AFTER it's been incremented
                pass  # We'll log on next validator run
                
            elif author == "validator_agent":
                # Log after each validator run - get the iteration AFTER loop_exit incremented it
                iteration = state.get("loop_iteration", 1)
                validator_raw = state.get("validator_results")
                if validator_raw:
                    try:
                        results = safe_parse_output(validator_raw, parse_validation_results)
                        if results and results.validation_status == "passed":
                            print(f"🔄 Iteration {iteration}/{self.max_validation_iterations}")
                            print(f"✅ Validation PASSED!")
                            print()
                        elif results:
                            print(f"🔄 Iteration {iteration}/{self.max_validation_iterations}")
                            print(f"❌ Validation failed with {results.error_count} error(s)")
                            for i, err in enumerate(results.errors[:3], 1):
                                print(f"   {i}. [{err.severity.upper()}] {err.file}: {err.message}")
                            if len(results.errors) > 3:
                                print(f"   ... and {len(results.errors) - 3} more")
                            print()
                    except Exception:
                        print(f"🔄 Iteration {iteration}/{self.max_validation_iterations}")
                        print()
                            
            elif author == "documentation_agent" and author not in completed_agents:
                completed_agents.add(author)
                print("-" * 80)
                print("STEP 4: Documentation Generation")
                print("-" * 80)
                print("✅ Documentation generated")
                print()
        
        session = await self.session_service.get_session(
            app_name="agents",
            user_id="user",
            session_id=WORKFLOW_SESSION_ID,
        )
        if not session:
            raise RuntimeError("Failed to read workflow session state")
        return session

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
    orchestrator = TerraformGeneratorOrchestrator(output_dir=output_dir)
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
