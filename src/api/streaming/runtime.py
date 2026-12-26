"""Explicit Linux relay process composition; absent/disabled configuration does nothing."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import time

import httpx
import uvicorn
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from api.storage.configure_provider import private_json
from .admission import Admission
from .authority import ProtectedAuthority
from .contracts import AUTHORITY_TIMEOUT, Refused, uuid
from .controller import Controller
from .http import create_app
from .mediamtx import MediaMTX
from .plane import PlaneStreams
from .watchdog import heartbeat


FIELDS={'version','enabled','tenant','generation','authorityUrl','authorityKey',
        'serviceKey','callbackSecret','listenPort','tlsKey','tlsCertificate','mediaConfig','publicHost','webOrigin'}


def configuration(path):
    value=private_json(path)
    if (type(value.get('version')) is not int or value['version']!=2
            or value.get('enabled') is not True or set(value)!=FIELDS):
        raise Refused('Explicit private stream configuration required')
    uuid(value['tenant']);uuid(value['generation'])
    if type(value['listenPort']) is not int or not 1024<=value['listenPort']<=65535:
        raise Refused('Invalid stream port')
    # Secret-bearing config is private_json-protected; no environment/default
    # credential search, generated keys, provider changes or schema bootstrap.
    for name in ('tlsKey','tlsCertificate','mediaConfig'):
        path=Path(value[name])
        if not path.is_absolute() or path.resolve()!=path or not path.is_file():
            raise Refused('Existing stream material required')
    native=private_json(value['mediaConfig'])
    from .native import configuration as native_configuration
    if native!=native_configuration(value):
        raise Refused('Private media policy required')
    return value


async def wait_for_first_tick(tick, running):
    """Reach the private management API within the existing watchdog budget."""
    async with asyncio.timeout(0.8):
        while running():
            try:
                await tick()
            except httpx.ConnectError:
                # The child may still be binding its loopback listener. No
                # heartbeat is emitted until a complete controller tick.
                await asyncio.sleep(0.025)
            else:
                return
    raise Refused('Stream process stopped')


async def reconcile(store, generation):
    # Four closes at 0.7s each leave room for the previous poll response
    # and the next poll request inside the five-second lease.
    rows = await store.outstanding(generation)
    for index, row in enumerate(rows):
        if index and index % 4 == 0:
            await store.outstanding(generation)
        await store.close(row['reservation_id'])
    if await store.outstanding(generation):
        raise Refused('Stream recovery incomplete')


async def run(value):
    async with PlaneStreams(value['tenant']) as store:
        await store.acquire(value['generation'])
        # Let any disconnected predecessor's independent watchdog expire before
        # reclaiming its rows. Daily reserved bytes are never refunded.
        await asyncio.sleep(1.1)
        await reconcile(store, value['generation'])
        async with httpx.AsyncClient(timeout=AUTHORITY_TIMEOUT,trust_env=False,limits=httpx.Limits(max_connections=32)) as client:
            authority=ProtectedAuthority(client,value['authorityUrl'],value['serviceKey'],
                Ed25519PublicKey.from_public_bytes(base64.b64decode(value['authorityKey'],validate=True)))
            admission=Admission(store,authority,value['generation'])
            app=create_app({value['tenant']:admission},authority.authenticate,value['callbackSecret'])
            server=uvicorn.Server(uvicorn.Config(app,host='0.0.0.0',port=value['listenPort'],
                ssl_keyfile=value['tlsKey'],ssl_certfile=value['tlsCertificate'],
                access_log=False,log_level='critical',proxy_headers=False))
            serving=asyncio.create_task(server.serve())
            read_fd,write_fd=os.pipe()
            guard=None
            try:
                async with asyncio.timeout(5):
                    refreshed = time.monotonic()
                    while not server.started:
                        if time.monotonic() - refreshed >= 2:
                            await store.outstanding(value['generation'])
                            refreshed = time.monotonic()
                        if serving.done(): raise Refused('Stream listener unavailable')
                        await asyncio.sleep(0.02)
                await store.outstanding(value['generation'])
                if serving.done(): raise Refused('Stream listener unavailable')
                guard=await asyncio.create_subprocess_exec(
                    sys.executable,str(Path(__file__).with_name('watchdog.py')),str(read_fd),value['mediaConfig'],
                    pass_fds=(read_fd,),stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
                os.close(read_fd);read_fd=None
                controller=Controller(admission,MediaMTX(client,'http://127.0.0.1:9997'),lambda:heartbeat(write_fd))

                async def tick():
                    await controller.tick()

                def running():
                    return guard.returncode is None and not serving.done()

                await wait_for_first_tick(tick, running)
                while running():
                    await asyncio.sleep(0.1)
                    if not running(): break
                    async with asyncio.timeout(0.8):
                        await tick()
                raise Refused('Stream process stopped')
            finally:
                os.close(write_fd)
                if read_fd is not None:os.close(read_fd)
                if guard is not None:
                    try:
                        await asyncio.wait_for(guard.wait(),2)
                    except TimeoutError:
                        if guard.returncode is None:
                            guard.kill()
                        await guard.wait()
                server.should_exit=True
                try:await asyncio.wait_for(serving,2)
                except TimeoutError:serving.cancel()


if __name__=='__main__':
    try:
        if len(sys.argv)!=2:raise Refused('Private configuration required')
        asyncio.run(run(configuration(sys.argv[1])))
    except Exception:
        raise SystemExit('Stream service unavailable; no private details reported') from None
