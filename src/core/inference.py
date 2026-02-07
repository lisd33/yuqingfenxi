import asyncio
from typing import List, Optional

from ..prompts.prompt import KNOWDEEP_DESCRIPTION, KNOWDEEP_INSTRUCTION

from agno.utils.log import logger
from agno.models.openai import OpenAIChat, OpenAILike
from agno.agent import Agent
from agno.eval.reliability import ReliabilityEval, ReliabilityResult


class KnowDeepAgent:
    def __init__(
        self,
        tools: Optional[List] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model_id: str = "gpt-4o",
        model_provider: Optional[str] = "openai",
    ):
        if model_provider == "openai":
            model = OpenAIChat(id=model_id, api_key=api_key)
        else:
            model = OpenAILike(
                id=model_id,
                api_key=api_key,
                base_url=base_url,
            )
        
        self.agent = Agent(
            model=model,
            tools=tools or [],
            description=KNOWDEEP_DESCRIPTION,
            instructions=KNOWDEEP_INSTRUCTION,
            debug_mode=False,
            add_datetime_to_context=True,
        )
        logger.info(f"KnowDeepAgent initialized with model: {model_id}")
    
    # 同步方法
    def run(self, message: str, stream: bool = False):
        logger.info(f"Running agent with message: {message[:50]}...")
        if stream:
            return self.agent.run(message, stream=True)
        return self.agent.run(message)
    
    def print_response(self, message: str, stream: bool = True):
        logger.info(f"Printing response for: {message[:50]}...")
        self.agent.print_response(message, stream=stream)
    
    # 异步方法
    async def arun(self, message: str, stream: bool = False):
        logger.info(f"Async running agent with message: {message[:50]}...")
        if stream:
            return await self.agent.arun(message, stream=True)
        return await self.agent.arun(message)
    
    async def aprint_response(self, message: str, stream: bool = True):
        logger.info(f"Async printing response for: {message[:50]}...")
        await self.agent.aprint_response(message, stream=stream)
    
    # 工具可靠性评估
    def eval_tool_reliability(
        self, 
        message: str, 
        expected_tool_calls: List[str],
        name: str = "Tool Call Reliability"
    ) -> Optional[ReliabilityResult]:
        """评估 Agent 是否调用了预期的工具"""
        logger.info(f"Running tool reliability eval: {name}")
        
        response = self.agent.run(message)
        evaluation = ReliabilityEval(
            name=name,
            agent_response=response,
            expected_tool_calls=expected_tool_calls,
        )
        result = evaluation.run(print_results=True)
        
        if result:
            logger.info(f"Eval passed: {result.passed}")
        return result
    
    async def aeval_tool_reliability(
        self, 
        message: str, 
        expected_tool_calls: List[str],
        name: str = "Tool Call Reliability"
    ) -> Optional[ReliabilityResult]:
        """异步评估 Agent 是否调用了预期的工具"""
        logger.info(f"Async running tool reliability eval: {name}")
        
        response = await self.agent.arun(message)
        evaluation = ReliabilityEval(
            name=name,
            agent_response=response,
            expected_tool_calls=expected_tool_calls,
        )
        result = await evaluation.arun(print_results=True)
        
        if result:
            logger.info(f"Eval passed: {result.passed}")
        return result