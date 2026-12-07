"""Start every simulator and the ops app with one command:  .venv/bin/python -m launcher

All run in one process on separate ports (separate base URLs, as in production) and share one
simulated clock. The ops app reaches the simulators over HTTP like any external system.
"""

import argparse
import asyncio
import importlib
import logging

import uvicorn

from ops import config

SIMULATORS = {  # service name -> module with `app`
    "marketplace": "simulators.marketplace.app",
    "dispatch": "simulators.dispatch.app",
    "weather": "simulators.weather.app",
    "crm": "simulators.crm.app",
    "actions": "simulators.actions.app",
}


def port_of(base_url: str) -> int:
    return int(base_url.rsplit(":", 1)[1].split("/")[0])


async def serve_all(host: str, log_level: str):
    servers = []
    svcs = config.services()
    for name, module in SIMULATORS.items():
        app = importlib.import_module(module).app
        port = port_of(svcs[name].base_url)
        servers.append(uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level=log_level)))
        print(f"  simulator  {name:<12} http://{host}:{port}   (stands in for: {svcs[name].stands_in_for})")
    from ops.web.app import create_app
    ops_port = config.ops_settings()["port"]
    servers.append(uvicorn.Server(uvicorn.Config(create_app(), host=host, port=ops_port, log_level=log_level)))
    print(f"  ops app    dashboard    http://{host}:{ops_port}")
    await asyncio.gather(*(s.serve() for s in servers))


def main():
    ap = argparse.ArgumentParser(description="Run simulators + ops app")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--log-level", default="warning")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING)
    print("Service Delivery Ops (synthetic data, simulated systems)")
    asyncio.run(serve_all(a.host, a.log_level))


if __name__ == "__main__":
    main()
