import argparse
import os
from pathlib import Path

import uvicorn

from .app import Application
from .browser import BrowserExecutor
from .config import Config
from .crypto import StartupError


def main():
    parser = argparse.ArgumentParser(description="AutoSign 独立后端")
    parser.add_argument("--directory", type=Path, required=True, help="独立数据目录的绝对路径")
    parser.add_argument("--database", required=True, help="新库文件名")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--private-port", type=int, choices=[18080], default=0)
    parser.add_argument("--origin", default="")
    parser.add_argument("--novnc-dir", type=Path)
    parser.add_argument("--proxy", default="")
    parser.add_argument("--bark-origin", action="append")
    parser.add_argument("--browser-proxy",
                        help="无凭据代理地址，含认证时使用 AUTOSIGN_BROWSER_PROXY")
    parser.add_argument("--direct-domains", default=os.getenv("AUTOSIGN_DIRECT_DOMAINS", ""))
    args = parser.parse_args()
    if args.browser_proxy and "@" in args.browser_proxy:
        parser.error("代理凭据请通过环境变量提供")
    proxy = args.browser_proxy
    if proxy is None:
        proxy = os.getenv("AUTOSIGN_BROWSER_PROXY", "")
    try:
        config = Config(args.directory, args.database, args.port,
                        os.environ.get("AUTOSIGN_MASTER_KEY", ""),
                        args.host, args.origin, args.proxy,
                        tuple(args.bark_origin or ("https://api.day.app",)),
                        private_port=args.private_port, browser_proxy=proxy,
                        trusted_hosts=os.getenv("AUTOSIGN_TRUSTED_HOSTS", ""),
                        direct_domains=args.direct_domains,
                        novnc_dir=args.novnc_dir)
        app = Application(config, executor=BrowserExecutor(config))
    except StartupError as exc:
        parser.error(str(exc))
    except Exception:
        parser.error("初始化失败")
    uvicorn.run(app, host=config.host, port=config.port, proxy_headers=False,
                access_log=False, ws_max_size=1048576, ws_max_queue=4,
                ws_per_message_deflate=False, log_level="critical", lifespan="on")


if __name__ == "__main__":
    main()
