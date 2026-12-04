import os
from dotenv import load_dotenv
from typing import Literal, Optional, Any
from pydantic import BaseModel, Field

from langchain_groq import ChatGroq
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from utils.config_loader import load_config

load_dotenv()


class ConfigLoader:
    def __init__(self):
        print("Loading config...")
        self.config = load_config()

    def __getitem__(self, key):
        return self.config[key]


class ModelLoader(BaseModel):
    model_provider: Literal["groq", "ollama", "ollama_cloud", "nvidia"] = "groq"
    config: Optional[ConfigLoader] = Field(default=None, exclude=True)

    class Config:
        arbitrary_types_allowed = True

    def model_post_init(self, __context: Any) -> None:
        self.config = ConfigLoader()

    def load_llm(self):
        print("LLM loading...")
        print(f"Loading model from provider: {self.model_provider}")

        if self.model_provider == "groq":
            print("Loading LLM from Groq...")

            groq_api_key = os.getenv("GROQ_API_KEY")

            if not groq_api_key:
                raise ValueError("GROQ_API_KEY is missing")

            model_name = self.config["llm"]["groq"]["model_name"]

            return ChatGroq(
                model=model_name,
                api_key=groq_api_key,
                temperature=0,
                max_tokens=8192
            )

        elif self.model_provider == "ollama":
            print("Loading LLM from local Ollama...")

            model_name = self.config["llm"]["ollama"]["model_name"]

            return ChatOllama(
                model=model_name,
                temperature=0
            )

        elif self.model_provider == "nvidia":
            print("Loading LLM from NVIDIA NIM...")

            api_key = os.getenv("NVIDIA_API_KEY")

            if not api_key:
                raise ValueError("NVIDIA_API_KEY is missing")

            model_name = self.config["llm"]["nvidia"]["model_name"]

            base_url = self.config["llm"]["nvidia"]["base_url"]

            return ChatOpenAI(
                model=model_name,
                api_key=api_key,
                base_url=base_url,
                temperature=0,
                max_tokens=512
            )

        elif self.model_provider == "ollama_cloud":
            print("Loading LLM from Ollama Cloud...")

            api_key = os.getenv("OLLAMA_API_KEY")

            if not api_key:
                raise ValueError("OLLAMA_API_KEY is missing")

            model_name = self.config["llm"]["ollama_cloud"]["model_name"]

            base_url = self.config["llm"]["ollama_cloud"].get(
                "base_url",
                "https://ollama.com/v1"
            )

            return ChatOpenAI(
                model=model_name,
                api_key=api_key,
                base_url=base_url,
                temperature=0
            )

        raise ValueError(f"Unsupported model provider: {self.model_provider}")