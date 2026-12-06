"""Launch FastAPI bound only to loopback, from the repository root."""

import uvicorn

from whatsapp_assistant.core.config import get_settings

if __name__ == "__main__":
    uvicorn.run(
        "whatsapp_assistant.main:app",
        host="127.0.0.1",
        port=get_settings().app_port,
        access_log=False,
    )
