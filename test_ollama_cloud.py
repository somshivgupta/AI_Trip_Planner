
import os
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_core.tools import tool

load_dotenv()


@tool
def multiply(a: int, b: int) -> int:
    """Multiply two integers."""
    return a * b


llm = ChatOpenAI(
    model="nvidia/nemotron-3.5-super-vl-120b-a12b",
    base_url="https://integrate.api.nvidia.com/v1",
    api_key=os.getenv("NVIDIA_API_KEY"),
    temperature=0,
    max_tokens=512,
)

llm_with_tools = llm.bind_tools([multiply])

response = llm_with_tools.invoke(
    "Use the multiply tool to calculate 25 multiplied by 16."
)

print("Response:", response.content)
print("Tool calls:", response.tool_calls)