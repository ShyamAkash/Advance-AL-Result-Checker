"""Delayed production-only cleanup. Messages carry file IDs, never student data."""
import asyncio
import logging
import os
import time
from uuid import UUID

from vercel.queue import Message, send, subscribe

from web import history
from web.store import PostgresStore
from web.blobs import VercelBlobs


async def schedule(file_id):
    if os.getenv('VERCEL_ENV') != 'production':
        return
    try:
        await asyncio.wait_for(send('expire-workbooks', {'file': str(file_id)},
                                    delay=14400, retention=86400),timeout=8)
    except Exception:
        logging.warning('Delayed workbook cleanup unavailable. Scheduled for the next sweep.')


@subscribe(topic='expire-workbooks', retry_after=300, max_attempts=10, max_concurrency=2)
async def remove(message: Message[dict[str,str]]):
    if os.getenv('VERCEL_ENV') == 'production':
        await asyncio.to_thread(history.expire,PostgresStore(),VercelBlobs(),UUID(message.payload['file']))


_next=0.0


def sweep(store,blobs):
    """Catch pre-migration files and failed deliveries during normal app use."""
    global _next
    if os.getenv('VERCEL_ENV') != 'production' or time.monotonic()<_next:
        return
    _next=time.monotonic()+60
    token=history.actor.set('system')
    try:
        with store.transaction() as conn:
            due=conn.execute("""SELECT id FROM result_files WHERE blob_removed_at IS NULL
                AND cleanup_due<=now() ORDER BY cleanup_due LIMIT 8""").fetchall()
        for row in due:
            try:
                history.expire(store,blobs,row['id'])
            except Exception:
                with store.transaction() as conn:
                    conn.execute("""UPDATE result_files SET cleanup_due=now()+interval '15 minutes'
                        WHERE id=%s AND blob_removed_at IS NULL""",(row['id'],))
                logging.warning('Workbook cleanup deferred')
    finally:
        history.actor.reset(token)
