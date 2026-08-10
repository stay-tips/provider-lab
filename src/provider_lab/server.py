import asyncio
import signal

import uvicorn

from provider_lab.app import management_app, provider_app, runtime


async def serve() -> None:
    provider_server = uvicorn.Server(
        uvicorn.Config(
            provider_app,
            host=runtime.settings.host,
            port=runtime.settings.provider_port,
            log_level="info",
        )
    )
    management_server = uvicorn.Server(
        uvicorn.Config(
            management_app,
            host=runtime.settings.host,
            port=runtime.settings.management_port,
            log_level="info",
        )
    )
    provider_server.install_signal_handlers = lambda: None
    management_server.install_signal_handlers = lambda: None

    loop = asyncio.get_running_loop()

    def stop() -> None:
        provider_server.should_exit = True
        management_server.should_exit = True

    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stop)

    await asyncio.gather(provider_server.serve(), management_server.serve())


def main() -> None:
    asyncio.run(serve())


if __name__ == "__main__":
    main()
