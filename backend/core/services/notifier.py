"""Real-time WebSocket notification service with strict bounded send timeout."""

import asyncio
from asgiref.sync import async_to_sync
import structlog
from ai.utils.redaction import redact_secrets

logger = structlog.get_logger(__name__)

WS_NOTIFY_TIMEOUT_SECONDS = 2.0


class WebSocketNotifier:
    """Handles real-time WebSocket notifications without risking blocking worker hangs."""

    def publish_progress(
        self,
        scan_id: str,
        stage_name: str,
        progress_pct: int = None,
        details: dict = None,
    ):
        """Publishes progress to the scan's WebSocket group with a bounded timeout."""
        try:
            from channels.layers import get_channel_layer

            channel_layer = get_channel_layer()
            if not channel_layer:
                return

            data = {"type": "stage_update", "stage": stage_name}
            if progress_pct is not None:
                data["progress_pct"] = progress_pct
            if details:
                data.update(details)

            async def _send():
                await asyncio.wait_for(
                    channel_layer.group_send(
                        f"scan_{scan_id}",
                        {"type": "scan_update", "data": data},
                    ),
                    timeout=WS_NOTIFY_TIMEOUT_SECONDS,
                )

            async_to_sync(_send)()
        except Exception as e:
            logger.warning(
                "notifier.websocket.skipped",
                error=redact_secrets(str(e)),
                scan_id=str(scan_id),
            )
