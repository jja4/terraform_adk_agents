"""
Test OpenAI GPT-4o-mini configuration with LiteLLM
"""
import os
from dotenv import load_dotenv
from google.adk.agents import LlmAgent
from google.adk.models.lite_llm import LiteLlm

load_dotenv()

print("Testing OpenAI GPT-4o-mini via LiteLLM")
print("=" * 80)

# Check if API key is set
openai_key = os.getenv("OPENAI_API_KEY")
if openai_key:
    print(f"✅ OPENAI_API_KEY is set (length: {len(openai_key)})")
else:
    print("❌ OPENAI_API_KEY is not set")
    exit(1)

print("\nCreating test agent with openai/gpt-4o-mini...")
try:
    test_agent = LlmAgent(
        model=LiteLlm(model="openai/gpt-4o-mini"),
        name="test_agent",
        instruction="You are a helpful assistant.",
    )
    print("✅ Agent created successfully")
    print(f"   Model: openai/gpt-4o-mini")
    print(f"   Agent name: {test_agent.name}")
except Exception as e:
    print(f"❌ Failed to create agent: {e}")
    exit(1)

print("\n" + "=" * 80)
print("Configuration test passed!")
print("=" * 80)