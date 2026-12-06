import importlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch


agent = importlib.import_module("agents.browser-agent.agent")
HOME = "http://127.0.0.1:18765/"
LINK = '- link "Open catalog" [ref=e3] [cursor=pointer]:\n  - /url: /catalog'
BOX = '- textbox "Keywords" [ref=e6]'


def reply(*decisions) -> SimpleNamespace:
    calls = []
    for name, arguments in decisions:
        function = SimpleNamespace(name=name, arguments=json.dumps(arguments))
        calls.append(SimpleNamespace(type="function", function=function))

    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))])


class BrowserAgentTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tools = []
        for name, fields in agent.MCP_FIELDS.items():
            properties = {field: {"type": "string"} for field in fields}
            tools.append(SimpleNamespace(name=name, description=name, inputSchema={"properties": properties}))

        tools.append(SimpleNamespace(name="browser_evaluate", description="Evaluate JS", inputSchema={}))
        self.session = SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=tools)))
        self.complete = AsyncMock()
        self.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.complete)))

    async def run_loop(self, approvals=()):
        return await agent.run_task(self.session, self.client, "local", "instructions", "Read the catalog",
                                    HOME, {agent.origin(HOME)}, set(approvals), 10)

    async def test_observe_act_verify_without_old_snapshots(self):
        self.complete.side_effect = [
            reply(("remember", {"fact": "Catalog is on this site"})),
            reply(("browser_click", {"target": "e3"})),
            reply(("finish_task", {"status": "completed", "answer": "Catalog loaded"})),
        ]
        home = agent.Page(HOME, LINK)
        catalog = agent.Page(HOME + "catalog", BOX)
        with (
            patch.object(agent, "call_browser", new_callable=AsyncMock, return_value=(True, "")) as browser,
            patch.object(agent, "observe", new_callable=AsyncMock, side_effect=[home, home, catalog])
        ):
            result = await self.run_loop(approvals=('browser_click=link "Open catalog"',))

        self.assertEqual(result, (True, "Catalog loaded"))
        self.assertEqual(browser.await_args_list, [
            call(self.session, "browser_navigate", {"url": HOME}),
            call(self.session, "browser_click", {"target": "e3"}),
        ])
        prompt = self.complete.await_args.kwargs["messages"][-1]["content"]
        self.assertIn(BOX, prompt)
        self.assertIn("Catalog is on this site", prompt)
        self.assertNotIn(LINK, prompt)
        tools = {tool["function"]["name"] for tool in self.complete.await_args.kwargs["tools"]}
        self.assertNotIn("browser_evaluate", tools)

    async def test_rejects_batch_external_url_stale_ref_and_unapproved_action(self):
        click = ("browser_click", {"target": "e3"})
        self.complete.side_effect = [
            reply(click, click),
            reply(("browser_navigate", {"url": "//other.test/catalog"})),
            reply(("browser_click", {"target": "e9"})),
            reply(("browser_click", {"target": "e3", "modifiers": ["Shift"]})),
            reply(click),
        ]
        with (
            patch.object(agent, "call_browser", new_callable=AsyncMock, return_value=(True, "")) as browser,
            patch.object(agent, "observe", new_callable=AsyncMock, return_value=agent.Page(HOME, LINK)),
            patch.object(agent.sys.stdin, "isatty", return_value=False)
        ):
            complete, answer = await self.run_loop()

        self.assertFalse(complete)
        self.assertIn("Approval was required", answer)
        browser.assert_awaited_once_with(self.session, "browser_navigate", {"url": HOME})

    async def test_changed_control_stops_repeated_stale_calls(self):
        self.complete.return_value = reply(("browser_click", {"target": "e3"}))
        old = agent.Page(HOME, LINK)
        changed = agent.Page(HOME, LINK.replace("e3", "e5"))
        with (
            patch.object(agent, "call_browser", new_callable=AsyncMock, return_value=(True, "")) as browser,
            patch.object(agent, "observe", new_callable=AsyncMock, side_effect=[old, changed])
        ):
            complete, answer = await self.run_loop(approvals=('browser_click=link "Open catalog"',))

        self.assertFalse(complete)
        self.assertIn("repeated browser_click", answer)
        browser.assert_awaited_once_with(self.session, "browser_navigate", {"url": HOME})

    async def test_checks_observed_redirect_origin(self):
        output = "### Page\n- Page URL: https://other.test/\n### Snapshot\n```yaml\n" + BOX + "\n```"
        with patch.object(agent, "call_browser", new_callable=AsyncMock, return_value=(True, output)):
            with self.assertRaisesRegex(agent.BrowserError, "authorized origins"):
                await agent.observe(self.session, {agent.origin(HOME)})

    def test_searches_long_view_and_requires_unique_preapproval(self):
        tree = ("- text: Irrelevant filler\n" * 600) + BOX
        self.assertNotIn(BOX, agent.page_view(tree))
        self.assertIn(BOX, agent.page_view(tree, "keywords"))
        duplicate = agent.Page(HOME, BOX + "\n" + BOX.replace("e6", "e7"))
        with patch.object(agent.sys.stdin, "isatty", return_value=False):
            self.assertFalse(agent.confirm("browser_type", duplicate, 'textbox "Keywords"', {"target": "e6"},
                                           {'browser_type=textbox "Keywords"'}))
