"""
Loop Exit Agent Module
======================

This module implements the LoopExitAgent, which monitors the validation loop
(Generator -> Critic -> Validator) and decides when to stop based on:
1. Successful validation (Validator passes and Critic approves)
2. Stagnation (repeated identical errors)
3. Max iterations (handled by LoopAgent, but monitored here)

ADK Features Demonstrated:
--------------------------
1. BaseAgent - Custom logic agent (not LLM-based)
2. State Management - Reads/writes shared session state
3. Event Actions - Triggers loop exit via escalate=True
"""

import logging
from typing import AsyncGenerator, Dict, Any, Optional

from google.adk.agents import BaseAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.events.event_actions import EventActions

from src.schemas import ValidatorOutput
from src.agents.critic_agent import parse_critic_results, should_continue_to_validator
from src.agents.validator_agent import parse_validation_results, should_regenerate
from src.agents.message_utils import safe_parse_output

logger = logging.getLogger(__name__)


def _result_signature(results: ValidatorOutput) -> str:
    """Canonical signature to detect repeated ValidatorOutput payloads."""
    parts = [
        results.validation_status,
        str(results.syntax_valid),
        str(results.configuration_valid),
        str(results.error_count),
    ]
    for error in results.errors:
        parts.append(f"{error.severity}:{error.file}:{error.message}:{error.fix}")
    return "|".join(parts)


def _update_stagnation(state: Dict[str, Any], key: str, signature: str) -> int:
    """Track how many consecutive iterations produced the same signature."""
    sig_key = f"{key}_signature"
    count_key = f"{key}_stagnant"
    previous = state.get(sig_key)
    if previous == signature:
        count = state.get(count_key, 0) + 1
    else:
        count = 1
    state[sig_key] = signature
    state[count_key] = count
    return count


class LoopExitAgent(BaseAgent):
    """Signals the LoopAgent to stop when validation converges or stagnates."""

    max_stagnant_iterations: int

    def __init__(
        self,
        name: str,
        description: str,
        max_stagnant_iterations: int,
    ):
        super().__init__(
            name=name,
            description=description,
            sub_agents=[],
            max_stagnant_iterations=max_stagnant_iterations,
        )


    async def _run_async_impl(
        self, ctx: InvocationContext
    ) -> AsyncGenerator[Event, None]:
        state = ctx.session.state
        state["loop_iteration"] = state.get("loop_iteration", 0) + 1

        critic_results = safe_parse_output(
            state.get("critic_results"), parse_critic_results
        )
        validator_results = safe_parse_output(
            state.get("validator_results"), parse_validation_results
        )

        reason: Optional[str] = None
        actions: Optional[EventActions] = None

        # Check if critic failed - if so, ignore validator and loop back to generator
        if critic_results is not None and not should_continue_to_validator(critic_results):
            # Critic found errors - loop continues (don't escalate)
            # Track stagnation in case we get stuck
            critic_signature = _result_signature(critic_results)
            critic_stagnant = _update_stagnation(state, "critic", critic_signature)
            
            if critic_stagnant >= self.max_stagnant_iterations:
                reason = "critic_stagnant"
                actions = EventActions(
                    escalate=True,
                    state_delta={"loop_exit_reason": reason},
                )
                state["loop_exit_reason"] = reason
                yield Event(author=self.name, actions=actions)
            # Otherwise, no event = loop continues to generator
            # Validator results are ignored since critic failed
            return

        # Critic passed - now check validator results
        if validator_results is not None:
            # Check if validator was skipped (summary contains "Skipped")
            if "Skipped" in validator_results.summary or "skipped" in validator_results.summary.lower():
                # Validator was skipped because critic failed
                # This shouldn't happen given the logic above, but handle it anyway
                return

            validator_signature = _result_signature(validator_results)
            validator_stagnant = _update_stagnation(state, "validator", validator_signature)

            # Check if validator passed
            if not should_regenerate(validator_results):
                # Validator passed - exit the loop successfully
                reason = "validation_success"
                actions = EventActions(
                    escalate=True,
                    state_delta={"loop_exit_reason": reason},
                )
            elif validator_stagnant >= self.max_stagnant_iterations:
                # Validator is stagnant - exit loop due to no progress
                reason = "validator_stagnant"
                actions = EventActions(
                    escalate=True,
                    state_delta={"loop_exit_reason": reason},
                )
            # Otherwise validator failed - loop continues (no event = generator reruns)

        if actions:
            state["loop_exit_reason"] = reason
            yield Event(author=self.name, actions=actions)
