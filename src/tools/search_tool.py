import asyncio
import json
import sys

from os import getenv
from typing import Any, Dict, List, Literal, Optional, Union

from tavily import AsyncTavilyClient, TavilyClient
from agno.tools import Toolkit


class SearchTool(Toolkit):
    def __init__(
        self,
        api_key: Optional[str] = None,
        max_tokens: int = 6000,
        search_depth: Literal["basic", "advanced"] = "basic",
        format: Literal["json", "markdown"] = "markdown",
        include_answer: bool = True,
        **kwargs,
    ):
        """
        Args:
            api_key: Tavily API key. If not provided, will use TAVILY_API_KEY env var.
            max_tokens: Maximum "token" budget for returned results (approx by len(json.dumps(...))).
            search_depth: Tavily search depth.
            format: Output format - json or markdown.
            include_answer: Include Tavily's generated answer when available.
            default_max_results: Default max_results for each query.
        """
        self.api_key = api_key or getenv("TAVILY_API_KEY")
        if not self.api_key:
            try:
                sys.stderr.write("[search:ERROR] TAVILY_API_KEY not provided\n")
                sys.stderr.flush()
            except Exception:
                pass

        self.client: TavilyClient = TavilyClient(api_key=self.api_key)
        self.async_client: AsyncTavilyClient = AsyncTavilyClient(api_key=self.api_key)

        self.search_depth: Literal["basic", "advanced"] = search_depth
        self.max_tokens: int = max_tokens
        self.format: Literal["json", "markdown"] = format
        self.include_answer: bool = include_answer

        tools = [self.search]
        async_tools = [(self.asearch, "search")]
        super().__init__(
            name="search",
            async_tools=async_tools, 
            tools=tools, 
            instructions="Perform web searches then returns the top search results. Accepts multiple queries.",
            **kwargs
        )

    def _contains_chinese(self, text: str) -> bool:
        return any("\u4E00" <= char <= "\u9FFF" for char in text)

    def _approx_tokens(self, obj: Any) -> int:
        try:
            return len(json.dumps(obj, ensure_ascii=False))
        except Exception:
            return len(str(obj))

    def _truncate_results(self, query: str, response: Dict[str, Any]) -> Dict[str, Any]:
        clean: Dict[str, Any] = {"query": query}

        if self.include_answer and isinstance(response, dict) and "answer" in response:
            clean["answer"] = response.get("answer")

        results = response.get("results", []) if isinstance(response, dict) else []
        clean_results: List[Dict[str, Any]] = []

        current = self._approx_tokens(clean)
        for r in results:
            item = {
                "title": r.get("title"),
                "url": r.get("url"),
                "content": r.get("content", ""),
                "score": r.get("score"),
            }
            item_tokens = self._approx_tokens(item)
            if current + item_tokens > self.max_tokens:
                break
            clean_results.append(item)
            current += item_tokens

        clean["results"] = clean_results
        return clean

    def _render_markdown(self, clean: Dict[str, Any]) -> str:
        q = clean.get("query", "")
        md_parts: List[str] = [f"# {q}\n"]

        if "answer" in clean and clean.get("answer"):
            md_parts.append("### Summary\n")
            md_parts.append(f"{clean.get('answer')}\n")

        results = clean.get("results", []) or []
        if not results:
            md_parts.append("\n_No results found._\n")
            return "\n".join(md_parts)

        md_parts.append("\n## Web Results\n")
        for idx, r in enumerate(results, 1):
            title = r.get("title") or "Untitled"
            url = r.get("url") or ""
            content = (r.get("content") or "").strip()
            score = r.get("score", None)

            md_parts.append(f"{idx}. [{title}]({url})")
            if score is not None:
                md_parts.append(f"   - score: {score}")
            if content:
                md_parts.append(f"   - {content}")
            md_parts.append("")

        return "\n".join(md_parts).strip()

    def _tavily_search(self, query: str, max_results: int = 5) -> Union[Dict[str, Any], str]:
        last_err: Optional[Exception] = None
        response: Dict[str, Any] = {}

        for i in range(5):
            try:
                country = "china" if self._contains_chinese(query) else "united states"
                response = self.client.search(
                    query=query,
                    max_results=max_results,
                    search_depth=self.search_depth,
                    country=country,
                    include_answer=self.include_answer,
                )
                last_err = None
                break
            except Exception as e:
                last_err = e
                if i == 4:
                    if self.format == "json":
                        return {"query": query, "error": str(e), "results": []}
                    return f"Tavily search failed for '{query}': {e}"

        if last_err is not None:
            if self.format == "json":
                return {"query": query, "error": str(last_err), "results": []}
            return f"Tavily search failed for '{query}': {last_err}"

        clean = self._truncate_results(query=query, response=response)
        if self.format == "json":
            return clean
        return self._render_markdown(clean)

    async def _async_tavily_search(self, query: str, max_results: int = 5) -> Union[Dict[str, Any], str]:
        last_err: Optional[Exception] = None
        response: Dict[str, Any] = {}

        for i in range(5):
            try:
                country = "china" if self._contains_chinese(query) else "united states"
                response = await self.async_client.search(
                    query=query,
                    max_results=max_results,
                    search_depth=self.search_depth,
                    country=country,
                    include_answer=self.include_answer,
                )
                last_err = None
                break
            except Exception as e:
                last_err = e
                if i == 4:
                    if self.format == "json":
                        return {"query": query, "error": str(e), "results": []}
                    return f"Tavily search failed for '{query}': {e}"

        if last_err is not None:
            if self.format == "json":
                return {"query": query, "error": str(last_err), "results": []}
            return f"Tavily search failed for '{query}': {last_err}"

        clean = self._truncate_results(query=query, response=response)
        if self.format == "json":
            return clean
        return self._render_markdown(clean)

    def search(self, query: List[str], max_results: int = 5) -> str:
        """
        Use this function to search the web for multiple queries.

        Args:
            query (List[str]): A list of search queries to execute.
            max_results (int): Maximum number of results per query. Default is 5.
        
        Returns:
            str: Search results in JSON or Markdown format.
        """
        outputs = [self._tavily_search(q, max_results=max_results) for q in query]

        if self.format == "json":
            return json.dumps(outputs, ensure_ascii=False)

        return "\n\n=======\n\n".join([o for o in outputs if isinstance(o, str)])

    async def asearch(self, query: List[str], max_results: int = 5) -> str:
        """
        Use this function to search the web for multiple queries.

        Args:
            query (List[str]): A list of search queries to execute.
            max_results (int): Maximum number of results per query. Default is 5.

        Returns:
            str: Search results in JSON or Markdown format.
        """
        tasks = [self._async_tavily_search(q, max_results=max_results) for q in query]
        outputs = await asyncio.gather(*tasks)

        if self.format == "json":
            return json.dumps(outputs, ensure_ascii=False)

        return "\n\n=======\n\n".join([o for o in outputs if isinstance(o, str)])
