"""合成浏览器页面。通过生产请求入口核对请求顺序、次数和禁止重放选项。"""

import asyncio
import json
from types import SimpleNamespace

from autosign.browser import Site
from autosign.executions import Job
from autosign.registry import validate


class Reply:
    def __init__(self, status, body):
        self.status = status
        self.raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        self.closed = False

    async def body(self):
        return self.raw.encode()

    async def dispose(self):
        self.closed = True


class Script(Site):
    def __init__(self, plugin, replies=(), pages=(), logged=True, token="TEST_HASH"):
        self.events = []
        self.replies = iter(replies)
        self.pages = iter(pages)
        self.logged = logged
        self.token = token
        self.responses = []
        self.context = SimpleNamespace(request=self)
        super().__init__(self, Job(validate(plugin), "id", "", self.mark))
        self.plugin = plugin

    def mark(self):
        self.events.append("mark")

    async def fetch(self, url, **options):
        assert options["max_retries"] == options["max_redirects"] == 0
        assert url.startswith(self.origin + "/")
        self.events.append((options["method"], url[len(self.origin):], options["form"]))
        item = next(self.replies)
        if isinstance(item, BaseException):
            raise item
        response = Reply(*item)
        self.responses.append(response)
        return response

    async def goto(self, path):
        self.events.append(path)
        status, self.text = next(self.pages)
        return status

    async def body(self):
        return self.text

    async def value(self, selector):
        return self.token

    async def has(self, selector):
        return self.logged if "logout" in selector else False

    async def pause(self, seconds):
        self.events.append(seconds)

    def run(self):
        result = asyncio.run(self.plugin.execute(self))
        assert all(response.closed for response in self.responses)
        return result
