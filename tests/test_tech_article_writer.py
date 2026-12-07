from importlib import import_module
import json
from pathlib import Path
from socket import AF_INET, SOCK_STREAM
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import quote

from haystack import component
from haystack.dataclasses import ChatMessage, ToolCall
from requests import Response, Session

from services import haystack_factory
from services.chat_session import create_chat_session


writer = import_module("agents.tech-article-writer-agent.agent")
search_agent = import_module("agents.web-search-agent.agent")
crawler = import_module("agents.web-search-agent.web_crawler")


class ArticleWriterTest(unittest.TestCase):
    def test_router_searches_crawls_and_saves_qwen_9b_article(self) -> None:
        router = import_module("agents.router-agent.agent")
        chat, _, _ = create_chat_session(router.build_agent())
        brief = "Write about Python's context managers for developers."
        official = "https://docs.python.org/3/reference/datamodel.html"
        other = "https://example.org/guide"
        search_page = Response()
        search_page.status_code = 200
        search_page._content = f"""
            <div class="result result--ad"><a class="result__a" href="https://example.net/ad">Ad</a></div>
            <div class="result"><a class="result__a" href="{other}">Other guide</a></div>
            <div class="result">
                <a class="result__a" href="//duckduckgo.com/l/?uddg={quote(official, safe='')}">Python</a>
                <a class="result__snippet">Language reference</a>
            </div>
        """.encode()
        search_page._content_consumed = True
        body = "Crawled source: A context manager defines the runtime context for a with statement. " * 3
        response = Response()
        response.status_code = 200
        response.url = official
        response.headers["Content-Type"] = "text/html; charset=utf-8"
        response._content = f"<html><nav>Navigation</nav><main><p>{body}</p></main></html>".encode()
        response._content_consumed = True
        delegation = ToolCall(
            tool_name="tech_article_writer_agent",
            arguments={"messages": [{"role": "user", "content": brief}]},
            id="article"
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(writer, "ARTICLES_DIR", Path(directory)),
            patch.object(haystack_factory, "load_model_config", return_value=None),
            patch.dict(sys.modules, {"haystack_integrations.components.websearch.ddgs": None}),
            patch.object(search_agent.requests, "post", return_value=search_page) as search,
            patch.object(crawler, "getaddrinfo", return_value=[
                (AF_INET, SOCK_STREAM, 6, "", ("93.184.216.34", 443))
            ]),
            patch.object(Session, "get", return_value=response) as fetch,
            patch.object(haystack_factory.OpenAIChatGenerator, "run", autospec=True) as generator,
        ):
            component.output_types(replies=list[ChatMessage])(generator)
            generator.side_effect = [
                {"replies": [ChatMessage.from_assistant(tool_calls=[delegation])]},
                {"replies": [ChatMessage.from_assistant("Python context manager official documentation")]},
                {"replies": [ChatMessage.from_assistant("[2, 1, 99]")]},
                {"replies": [ChatMessage.from_assistant("# Python Context Managers\n\nUse a context manager [1].")]},
                {"replies": [ChatMessage.from_assistant("The article is saved.")]},
            ]
            self.assertEqual(chat(brief), "The article is saved.")
            paths = list(Path(directory).glob("*/article.md"))
            self.assertEqual(len(paths), 1)
            markdown = paths[0].read_text(encoding="utf-8")

        search.assert_called_once_with(
            search_agent.DUCKDUCKGO_HTML, data={"q": "Python context manager official documentation"}, timeout=(5, 15)
        )
        candidates = json.loads(generator.call_args_list[2].kwargs["messages"][-1].text)["candidates"]
        self.assertEqual([candidate["url"] for candidate in candidates.values()], [other, official])
        self.assertEqual(candidates["2"]["snippet"], "Language reference")
        self.assertEqual(fetch.call_args_list[0].args[0], official)
        drafting = generator.call_args_list[3]
        self.assertTrue(drafting.args[0].model.endswith("/Qwen3.5-9B-4bit"))
        material = json.loads(drafting.kwargs["messages"][-1].text)
        self.assertIn("Crawled source", material["sources"][0]["text"])
        self.assertNotIn("Navigation", material["sources"][0]["text"])
        self.assertEqual(len(material["sources"]), 1)
        self.assertIn(f"## References\n\n1. <{official}>", markdown)
        self.assertNotIn(other, markdown)
        returned = generator.call_args_list[-1].kwargs["messages"][-1].tool_call_result.result
        self.assertIn(str(paths[0]), returned)

    def test_each_article_has_its_own_directory_and_invalid_citations_leave_no_file(self) -> None:
        sources = [{"number": 1, "url": "https://docs.python.org/"}]
        draft = "# Example\n\nSource [1]."
        with TemporaryDirectory() as directory, patch.object(writer, "ARTICLES_DIR", Path(directory)):
            first = writer.save_article(draft, sources)
            second = writer.save_article(draft, sources)
            self.assertNotEqual(first.parent, second.parent)
            with self.assertRaisesRegex(ValueError, "did not cite"):
                writer.save_article("# Example\n\nInvented source [2].", sources)

            self.assertEqual(set(Path(directory).glob("*/article.md")), {first, second})

    def test_workflow_reports_no_sources_without_saving_an_article(self) -> None:
        profile = haystack_factory.load_agent_profile("tech-article-writer-agent")
        with (
            TemporaryDirectory() as directory,
            patch.object(writer, "ARTICLES_DIR", Path(directory)),
            patch.object(search_agent, "find_reference_urls", return_value=[]),
            self.assertLogs(writer.logger, level="ERROR") as diagnostics,
        ):
            result = writer.run_workflow("Explain Python context managers.", profile)
            self.assertEqual(result["exit_reason"], "error")
            self.assertIn("No readable technical references", result["last_message"].text)
            self.assertEqual(list(Path(directory).iterdir()), [])

        trace = "\n".join(diagnostics.output)
        self.assertIn("Technical article workflow failed in research", trace)
        self.assertIn("Traceback (most recent call last):", trace)
        self.assertIn("ValueError: No readable technical references", trace)

    def test_search_falls_back_when_the_model_returns_no_query(self) -> None:
        brief = "Explain Python context managers"
        with (
            patch.object(search_agent, "create_registered_agent") as build,
            patch.object(search_agent, "search_candidates", return_value=[]) as search,
            self.assertLogs(search_agent.logger, level="WARNING"),
        ):
            model = build.return_value
            model.run.return_value = {"last_message": ChatMessage.from_assistant(), "exit_reason": "length"}
            self.assertEqual(search_agent.find_reference_urls(brief), [])

        search.assert_called_once_with(brief)
        self.assertEqual(model.run.call_args.kwargs["generation_kwargs"]["extra_body"], {
            "chat_template_kwargs": {"enable_thinking": False}
        })

    def test_search_continues_on_stack_overflow_after_duckduckgo_challenge(self) -> None:
        challenge = Response()
        challenge.status_code = 202
        challenge._content = b'<form id="challenge-form"></form>'
        challenge._content_consumed = True
        results = Response()
        results.status_code = 200
        url = "https://stackoverflow.com/questions/59160447/how-do-i-make-my-highly-skewed-join-complete-in-spark-sql"
        results._content = json.dumps({"items": [{
            "link": url, "title": "Highly skewed joins in Spark SQL", "tags": ["apache-spark"]
        }]}).encode()
        results._content_consumed = True
        with (
            patch.dict(sys.modules, {"haystack_integrations.components.websearch.ddgs": None}),
            patch.object(search_agent.requests, "post", return_value=challenge),
            patch.object(search_agent.requests, "get", return_value=results) as stack_search,
            self.assertLogs(search_agent.logger, level="WARNING") as logs,
        ):
            candidates = search_agent.search_candidates("PySpark salting")

        self.assertEqual([candidate["url"] for candidate in candidates], [url])
        self.assertIn("Using Stack Overflow search", logs.output[0])
        self.assertEqual(stack_search.call_args.args[0], search_agent.STACK_EXCHANGE_SEARCH)
        self.assertEqual(stack_search.call_args.kwargs["params"]["q"], "PySpark salting")

    def test_supplied_sources_skip_search(self) -> None:
        url = "https://spark.apache.org/docs/latest/sql-performance-tuning.html"
        with patch.object(search_agent, "create_registered_agent") as build:
            self.assertEqual(search_agent.find_reference_urls(f"Use <{url}> and ({url})."), [url])

        build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
