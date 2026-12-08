"""WebSocket consumers for real-time scan streaming."""

import json
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer


class ScanStatusConsumer(AsyncWebsocketConsumer):
    @database_sync_to_async
    def _get_scan_snapshot(self, scan_id: str):
        from core.models import Scan
        from core.services.orchestrator import ScanOrchestrationService

        scan = Scan.objects.filter(id=scan_id).first()
        if not scan:
            return None
        scan = ScanOrchestrationService.recover_stale_scan(scan)
        return {
            'id': str(scan.id),
            'status': scan.status,
            'current_stage': scan.current_stage,
            'stage': scan.stage_label,
            'stage_label': scan.stage_label,
            'progress_pct': scan.progress_pct,
            'progress': {
                'processed_files': scan.processed_files,
                'total_files': scan.total_files,
            },
            'ai_status': scan.ai_status,
            'ai_error': scan.ai_error,
            'total_vulnerabilities': scan.total_vulnerabilities,
            'error_message': scan.error_message,
        }

    async def connect(self):
        self.scan_id = self.scope['url_route']['kwargs']['scan_id']
        self.room_group_name = f'scan_{self.scan_id}'

        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )
        await self.accept()

        snapshot = await self._get_scan_snapshot(self.scan_id)
        if snapshot:
            await self.send(text_data=json.dumps({
                'type': 'scan_update',
                'data': snapshot,
            }))

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(
            self.room_group_name,
            self.channel_name
        )

    async def scan_update(self, event):
        """Receive message from room group and send to WebSocket."""
        await self.send(text_data=json.dumps({
            'type': 'scan_update',
            'data': event['data']
        }))
        
    async def agent_update(self, event):
        """Receive agent flow updates (e.g. Heuristic -> Critic -> Patch)."""
        await self.send(text_data=json.dumps({
            'type': 'agent_update',
            'data': event['data']
        }))
