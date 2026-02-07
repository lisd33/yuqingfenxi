import aiohttp
import asyncio
import os
import json
import time
import requests
import sys

from ..prompts.prompt import EXTRACTOR_PROMPT

import tiktoken
from typing import Optional, Union, List
from openai import AsyncOpenAI, OpenAI
from agno.tools import Toolkit


class _StderrLogger:
    _LEVEL_ORDER = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40}

    def __init__(self) -> None:
        level = os.getenv("KNOWDEEP_LOG_LEVEL", "WARNING").upper()
        self.threshold = self._LEVEL_ORDER.get(level, 30)

    def _emit(self, level: str, message: str) -> None:
        if self._LEVEL_ORDER.get(level, 30) < self.threshold:
            return
        try:
            sys.stderr.write(f"[visit:{level}] {message}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def debug(self, message: str) -> None:
        self._emit("DEBUG", message)

    def info(self, message: str) -> None:
        self._emit("INFO", message)

    def warning(self, message: str) -> None:
        self._emit("WARNING", message)

    def error(self, message: str) -> None:
        self._emit("ERROR", message)


logger = _StderrLogger()

def truncate_to_tokens(text: str, max_tokens: int = 95000) -> str:
    encoding = tiktoken.get_encoding("cl100k_base")

    tokens = encoding.encode(text)
    if len(tokens) <= max_tokens:
        return text
    
    truncated_tokens = tokens[:max_tokens]
    return encoding.decode(truncated_tokens)

class VisitTool(Toolkit):
    def __init__ (
        self,
        summary_model_name: Optional[str] = None,
        openai_api_key: Optional[str] = None,
        openai_base_url: Optional[str] = None,
        jina_api_key: Optional[str] = None,
        **kwargs,
    ):
        self.summary_model_name = summary_model_name or os.getenv("SUMMARY_MODEL_NAME", "")
        if not self.summary_model_name:
            logger.error("SUMMARY_MODEL_NAME not provided")
            raise ValueError("SUMMARY_MODEL_NAME not provided")
        self.openai_api_key = openai_api_key or os.getenv("OPENAI_API_KEY")
        if not self.openai_api_key:
            logger.error("OPENAI_API_KEY not provided")
            raise ValueError("OPENAI_API_KEY not provided")
        self.jina_api_key = jina_api_key or os.getenv("JINA_API_KEY")
        if not self.jina_api_key:
            logger.error("JINA_API_KEY not provided")
            raise ValueError("JINA_API_KEY not provided")
        self.openai_client = OpenAI(
            api_key=self.openai_api_key,
            base_url=openai_base_url if openai_base_url else "https://api.openai.com/v1"
        )
        self.openai_aclient = AsyncOpenAI(
            api_key=self.openai_api_key,
            base_url=openai_base_url if openai_base_url else "https://api.openai.com/v1"
        )
        self._aiohttp_timeout = aiohttp.ClientTimeout(total=50)
        self._aiohttp_connector: Optional[aiohttp.TCPConnector] = None
        self._aiohttp_session: Optional[aiohttp.ClientSession] = None
        self._jina_sem: Optional[asyncio.Semaphore] = None
        tools = [self.visit]
        async_tools = [(self.avisit, "visit")]
        super().__init__(
            name="visit",
            async_tools=async_tools, 
            tools=tools,
            instructions="Read content from a given URL, summarizing it if necessary.",
            **kwargs
        )
    
    async def _get_aiohttp_session(self) -> aiohttp.ClientSession:
        if self._aiohttp_session is None or self._aiohttp_session.closed:
            if self._aiohttp_connector is None or self._aiohttp_connector.closed:
                self._aiohttp_connector = aiohttp.TCPConnector(limit=50, ttl_dns_cache=300)
            if self._jina_sem is None:
                self._jina_sem = asyncio.Semaphore(10)
            self._aiohttp_session = aiohttp.ClientSession(
                timeout=self._aiohttp_timeout,
                connector=self._aiohttp_connector,
            )
        return self._aiohttp_session
    
    async def aclose(self) -> None:
        if self._aiohttp_session is not None and not self._aiohttp_session.closed:
            await self._aiohttp_session.close()
        if self._aiohttp_connector is not None and not self._aiohttp_connector.closed:
            await self._aiohttp_connector.close()
    
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.aclose()


    def _call_server(self, msgs, max_retries=2):
        model_name = self.summary_model_name
        for attempt in range(max_retries):
            try:
                chat_response = self.openai_client.chat.completions.create(
                    model=model_name,
                    messages=msgs,
                    temperature=0.7
                )
                content = chat_response.choices[0].message.content
                if content:
                    try:
                        json.loads(content)
                    except:
                        # extract json from string 
                        left = content.find('{')
                        right = content.rfind('}') 
                        if left != -1 and right != -1 and left <= right: 
                            content = content[left:right+1]
                    return content
            except Exception as e:
                logger.warning(f"API call failed (attempt {attempt + 1}): {e}")
                if attempt == (max_retries - 1):
                    return ""
                continue    
    

    async def _acall_server(self, msgs, max_retries=2):
        model_name = self.summary_model_name
        for attempt in range(max_retries):
            try:
                chat_response = await self.openai_aclient.chat.completions.create(
                    model=model_name,
                    messages=msgs,
                    temperature=0.7
                )
                content = chat_response.choices[0].message.content
                if content:
                    try:
                        json.loads(content)
                    except:
                        # extract json from string 
                        left = content.find('{')
                        right = content.rfind('}') 
                        if left != -1 and right != -1 and left <= right: 
                            content = content[left:right+1]
                    return content
            except Exception as e:
                logger.warning(f"API call failed (attempt {attempt + 1}): {e}")
                if attempt == (max_retries - 1):
                    return ""
                continue
    

    def _jina_readpage(self, url: str) -> str:
        max_retries = 3
        headers = {"Authorization": f"Bearer {self.jina_api_key}"}
        for attempt in range(max_retries):
            try:
                response = requests.get(f"https://r.jina.ai/{url}", headers=headers, timeout=50)
                if response.status_code == 200:
                    webpage_content = response.text
                    return webpage_content
                else:
                    logger.warning(f"Jina readpage error: {response.text}")
                    raise ValueError("jina readpage error")
            except Exception as e:
                logger.warning(f"Failed to read page (attempt {attempt + 1}): {e}")
                time.sleep(0.5)
                if attempt == max_retries - 1:
                    return "[visit] Failed to read page."
        return "[visit] Failed to read page."
    

    def _html_readpage_jina(self, url: str) -> str:
        content = self._jina_readpage(url)
        if (content 
            and not content.startswith("[visit] Failed to read page.") 
            and content != "[visit] Empty content." 
            and not content.startswith("[document_parser]")):
            return content
        return "[visit] Failed to read page."


    async def _ajina_readpage(self, url: str) -> str:
        max_retries = 3
        headers = {"Authorization": f"Bearer {self.jina_api_key}"}
        session = await self._get_aiohttp_session()

        for attempt in range(max_retries):
            try:
                async with self._jina_sem:
                    async with session.get(
                        f"https://r.jina.ai/{url}",
                        headers=headers,
                    ) as response:
                        if response.status == 200:
                            return await response.text()

                        text = await response.text()
                        logger.warning(f"Jina readpage error: {text}")
                        raise ValueError("jina readpage error")

            except Exception as e:
                logger.warning(f"Failed to read page (attempt {attempt + 1}): {e}")
                await asyncio.sleep(0.5)

        return "[visit] Failed to read page."

    async def _ahtml_readpage_jina(self, url: str) -> str:
        content = await self._ajina_readpage(url)
        if (content 
            and not content.startswith("[visit] Failed to read page.") 
            and content != "[visit] Empty content." 
            and not content.startswith("[document_parser]")):
            return content
        return "[visit] Failed to read page."
    
    
    def _readpage_jina(self, url: str, goal: str) -> str:
        """Attempt to read webpage content by alternating between jina and aidata services.

        Args:
            url: The URL to read
            goal: The goal/purpose of reading the page
            
        Returns:
            str: The webpage content or error message
        """
        logger.info(f"Starting to read page: {url}")
        
        summary_page_func = self._call_server
        max_retries = 1

        content = self._html_readpage_jina(url)

        if content and not content.startswith("[visit] Failed to read page.") and content != "[visit] Empty content." and not content.startswith("[document_parser]"):
            logger.debug(f"Successfully fetched content from {url}, length: {len(content)}")
            content = truncate_to_tokens(content, max_tokens=95000)
            messages = [{
                "role": "user",
                "content": EXTRACTOR_PROMPT.replace("{webpage_content}", content).replace("{goal}", goal),
            }]
            parse_retry_times = 0
            raw = summary_page_func(messages, max_retries=max_retries)
            raw = raw or ""
            summary_retries = 3

            if raw == "":
                summary_retries = -1
            
            while len(raw) < 10 and summary_retries >= 0:
                truncate_length = int(0.7 * len(content)) if summary_retries > 0 else 25000
                logger.warning(
                    f"Summary attempt {3 - summary_retries + 1}/3 for {url}, "
                    f"content length: {len(content)}, truncating to {truncate_length} chars"
                )
                content = content[:truncate_length]
                extraction_prompt = EXTRACTOR_PROMPT.replace("{webpage_content}", content).replace("{goal}", goal)
                messages = [{"role": "user", "content": extraction_prompt}]
                raw = summary_page_func(messages, max_retries=max_retries)
                raw = raw or ""
                summary_retries -= 1

            raw = raw or ""
            raw = raw.replace("```json", "").replace("```", "").strip()
            while parse_retry_times < 3:
                try:
                    raw = json.loads(raw)
                    logger.debug(f"Successfully parsed JSON response for {url}")
                    break
                except:
                    logger.warning(f"JSON parse failed for {url}, attempt {parse_retry_times + 1}/3")
                    raw = summary_page_func(messages, max_retries=max_retries)
                    raw = raw or ""
                    parse_retry_times += 1
            
            if parse_retry_times >= 3:
                logger.error(f"Failed to parse JSON after 3 attempts for {url}")
                useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
                useful_information += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
                useful_information += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
            else:
                logger.info(f"Successfully extracted information from {url}")
                useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
                useful_information += "Evidence in page: \n" + str(raw.get("evidence", "")) + "\n\n"
                useful_information += "Summary: \n" + str(raw.get("summary", "")) + "\n\n"

            if len(useful_information) < 10 and summary_retries < 0:
                logger.error(f"Could not generate valid summary after maximum retries for {url}")
                useful_information = "[visit] Failed to read page"
            
            return useful_information

        else:
            logger.error(f"Failed to fetch content from {url}")
            useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
            useful_information += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
            useful_information += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
            return useful_information
    
    async def _areadpage_jina(self, url: str, goal: str) -> str:
        """Attempt to read webpage content by alternating between jina and aidata services.

        Args:
            url: The URL to read
            goal: The goal/purpose of reading the page
        Returns:
            str: The webpage content or error message
        """
        logger.info(f"Starting to read page: {url}")
        
        summary_page_func = self._acall_server
        max_retries = 1

        content = await self._ahtml_readpage_jina(url)

        if content and not content.startswith("[visit] Failed to read page.") and content != "[visit] Empty content." and not content.startswith("[document_parser]"):
            logger.debug(f"Successfully fetched content from {url}, length: {len(content)}")
            content = truncate_to_tokens(content, max_tokens=95000)
            messages = [{
                "role": "user",
                "content": EXTRACTOR_PROMPT.replace("{webpage_content}", content).replace("{goal}", goal),
            }]
            parse_retry_times = 0
            raw = await summary_page_func(messages, max_retries=max_retries)
            raw = raw or ""
            summary_retries = 3

            if raw == "":
                summary_retries = -1
            
            while len(raw) < 10 and summary_retries >= 0:
                truncate_length = int(0.7 * len(content)) if summary_retries > 0 else 25000
                logger.warning(
                    f"Summary attempt {3 - summary_retries + 1}/3 for {url}, "
                    f"content length: {len(content)}, truncating to {truncate_length} chars"
                )
                content = content[:truncate_length]
                extraction_prompt = EXTRACTOR_PROMPT.replace("{webpage_content}", content).replace("{goal}", goal)
                messages = [{"role": "user", "content": extraction_prompt}]
                raw = await summary_page_func(messages, max_retries=max_retries)
                raw = raw or ""
                summary_retries -= 1

            raw = raw or ""
            raw = raw.replace("```json", "").replace("```", "").strip()
            while parse_retry_times < 3:
                try:
                    raw = json.loads(raw)
                    logger.debug(f"Successfully parsed JSON response for {url}")
                    break
                except:
                    logger.warning(f"JSON parse failed for {url}, attempt {parse_retry_times + 1}/3")
                    raw = await summary_page_func(messages, max_retries=max_retries)
                    raw = raw or ""
                    parse_retry_times += 1
            
            if parse_retry_times >= 3:
                logger.error(f"Failed to parse JSON after 3 attempts for {url}")
                useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
                useful_information += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
                useful_information += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
            else:   
                logger.info(f"Successfully extracted information from {url}")
                useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
                useful_information += "Evidence in page: \n" + str(raw.get("evidence", "")) + "\n\n"
                useful_information += "Summary: \n" + str(raw.get("summary", "")) + "\n\n"
            if len(useful_information) < 10 and summary_retries < 0:
                logger.error(f"Could not generate valid summary after maximum retries for {url}")
                useful_information = "[visit] Failed to read page"
            return useful_information
        else:
            logger.error(f"Failed to fetch content from {url}")
            useful_information = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=url, goal=goal)
            useful_information += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
            useful_information += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
            return useful_information
        
    def visit(self, url: Union[str, List[str]], goal: str)-> str:
        """Visit webpage(s) and return the summary of the content.

        Args:
            url: The URL(s) of the webpage(s) to visit. Can be a single URL or list of URLs.
            goal: The goal/purpose of visiting the webpage(s), used to guide content extraction.
        
        Returns:
            str: Summarized content from the webpage(s) relevant to the specified goal.
        """
        if isinstance(url, str):
            s = url.strip()
            if s.startswith("[") and s.endswith("]"):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, list):
                        url = parsed
                except Exception:
                    pass
        if isinstance(url, str):
            return self._readpage_jina(url, goal)
        else:
            response = []
            start_time = time.time()
            for u in url:
                if time.time() - start_time > 900:
                    cur_response = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=u, goal=goal)
                    cur_response += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
                    cur_response += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
                else:
                    try:
                        cur_response = self._readpage_jina(u, goal)
                    except Exception as e:
                        cur_response = f"Error fetching {u}: {str(e)}"
                response.append(cur_response)
            response = "\n=======\n".join(response)
        
        logger.debug(f"Summary Length {len(response)}")
        return response.strip()

    async def avisit(self, url: Union[str, list[str]], goal: str) -> str:
        """Visit webpage(s) and return the summary of the content.

        Args:
            url: The URL(s) of the webpage(s) to visit. Can be a single URL or list of URLs.
            goal: The goal/purpose of visiting the webpage(s), used to guide content extraction.
        
        Returns:
            str: Summarized content from the webpage(s) relevant to the specified goal.
        """
        if isinstance(url, str):
            s = url.strip()
            if s.startswith("[") and s.endswith("]"):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, list):
                        url = parsed
                except Exception:
                    pass
        if isinstance(url, str):
            return await self._areadpage_jina(url, goal)
        else:
            start_time = time.time()
            async def _one(u: str) -> str:
                if time.time() - start_time > 900:
                    cur_response = "The useful information in {url} for user goal {goal} as follows: \n\n".format(url=u, goal=goal)
                    cur_response += "Evidence in page: \n" + "The provided webpage content could not be accessed. Please check the URL or file format." + "\n\n"
                    cur_response += "Summary: \n" + "The webpage content could not be processed, and therefore, no information is available." + "\n\n"
                    return cur_response
                try:
                    return await self._areadpage_jina(u, goal)
                except Exception as e:
                    return f"Error fetching {u}: {str(e)}"

            results = await asyncio.gather(*[_one(u) for u in url])
            response = "\n=======\n".join(results)

        logger.debug(f"Summary Length {len(response)}")
        return response.strip()
