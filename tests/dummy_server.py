#
# must set JTEST_JS_DIR when running to be root of hass-alert2-ui
#
# For instructions on how to run, see
#    https://github.com/redstone99/hass-alert2#testing
#
#
import asyncio
import logging
logging.basicConfig(level=logging.INFO)
_LOGGER = logging.getLogger('dummy_server') # or None for root logger
import sys
import os
from pathlib import Path
from homeassistant.setup import async_setup_component
if os.environ.get('JTESTDIR'):
    sys.path.insert(0, os.environ['JTESTDIR'])
from custom_components.alert2 import (DOMAIN, Alert2Data)
import custom_components.alert2 as alert2
import custom_components.alert2.entities as a2Entities
import custom_components.alert2.ui as a2Ui
from homeassistant.components import http
from aiohttp.web import middleware
from homeassistant import config as conf_util
#import homeassistant.auth as hauth
from homeassistant.components import history
from homeassistant.components.http.const import KEY_AUTHENTICATED, KEY_HASS_USER
from homeassistant.components.http.config import async_get_and_load_store
from homeassistant.components.http import HomeAssistantView
import homeassistant.components.websocket_api.auth as wsauth
from homeassistant.components.http.data_validator import RequestDataValidator
from homeassistant.setup import (
    SetupPhases,
    async_start_setup,
    #async_when_setup_or_start,
)
#from homeassistant.auth.models import  User
import voluptuous as vol
from aiohttp import web
from typing import Any
import pytest

import pytest_homeassistant.components.recorder.common



@pytest.fixture(autouse=True)
def set_module_log_level(caplog):
    #caplog.set_level(logging.INFO, logger=None)
    global _LOGGER
    #logging.basicConfig(level=logging.WARNING)
    rootLogger = logging.getLogger(None) # get root logger
    rootLogger.setLevel(logging.INFO)
    _LOGGER = logging.getLogger('dummy_server')
    _LOGGER.setLevel(logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    
#from tests.components.recorder.common import (
#    async_wait_recording_done,
#)

done = asyncio.Condition()

class FakeStore:
    def __init__(self, data):
        self.data = data
    async def async_load(self):
        return self.data
    def async_delay_save(self, data_to_save, delaytime):
        pass

def getInitUiCfg():
    return { 'nextAlertUiId': 1,
             'defaults': {},
             'alertInfos': [],
             'topLevelOptions': {},
             'oneTime': {},
            }

class JTestView(HomeAssistantView):
    def __init__(self, hass, hass_storage, monkeypatch):
        self.hass = hass
        self.hass_storage = hass_storage
        self.monkeypatch = monkeypatch
        self.realStore = None
    url = "/api/alert2test/tcheck"
    name = "api:alert2test:tcheck"
    @RequestDataValidator(vol.Schema({
        vol.Exclusive('stage', 'op'): str
    }, extra=vol.ALLOW_EXTRA))
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        gad = self.hass.data[DOMAIN]
        if 'stage' in data:
            if data['stage'] == 'getUiData':
                await self.hass.async_block_till_done()
                return self.json(gad.uiMgr.storeData)
            elif data['stage'] == 'reset':
                await self.hass.async_block_till_done()
                uiCfg = getInitUiCfg()
                if 'uiCfg' in data and isinstance(data['uiCfg'], dict):
                    # There's one test that uses uiYaml to set up an invalid config.
                    # We need to temporarily override the store used inside uiMgr to make it work.
                    # So we keep around the original store used in the var realStore to restore things afterwards so subsequent tests work.
                    uiCfg = data['uiCfg']
                    _LOGGER.info(f'Setting uiCfg to {uiCfg}')
                    assert self.realStore == None
                    self.realStore = gad.uiMgr._store
                    gad.uiMgr._store = FakeStore(uiCfg)
                else:
                    if self.realStore != None:
                        gad.uiMgr._store = self.realStore
                        self.realStore = None
                self.hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                                        'data': uiCfg }
                #if 'uiYaml' in data and isinstance(data['uiYaml'], dict):
                #gad.uiMgr.saveTopConfig({ 'defaults': {} })
                cfg = {'alert2': {}}
                if 'yaml' in data and isinstance(data['yaml'], dict):
                    cfg['alert2'] = data['yaml']
                async def fake_cfg(thass):
                    return cfg
                with self.monkeypatch.context() as m:
                    m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
                    await gad.reload_service_handler(None)
            elif data['stage'] == 'setEnt':
                _LOGGER.info(f'test server setting ent {data["entity_id"]} to {data["state"]}')
                self.hass.states.async_set(data['entity_id'], data['state'])
            elif data['stage'] == 'exit':
                async with done:
                    await done.notify()
            else:
                _LOGGER.error(f'Got bad tcheck stage data={data}')
                assert False
        else:
            _LOGGER.error(f'Got bad tcheck missing stage data={data}')
            assert False
        return self.json({})


#@pytest.mark.parametrize("enable_schema_validation", [False])
#
# pytest_homeassistant_custom_component/plugins.py::async_test_recorder is broken
# you need to comment out autoSpec=True from the 'with' block except for first two and second to last one.
# And also set autouse to False in disable_http_server
#
async def test_server(recorder_mock, hass, hass_storage, monkeypatch, hass_access_token):
    #async def test_server(recorder_mock, enable_custom_integrations, hass, hass_storage, monkeypatch, hass_access_token):
    cfg = {'alert2': {},
           http.DOMAIN: {http.CONF_SERVER_PORT: 50005}
           }

    oldAsyncHandle = wsauth.AuthPhase.async_handle
    async def fake_handle(obj, msg):
        #_LOGGER.warning(f'replacing {msg["access_token"]} with {hass_access_token}')
        msg['access_token'] = hass_access_token
        return await oldAsyncHandle(obj, msg)
    monkeypatch.setattr(wsauth.AuthPhase, 'async_handle', fake_handle)

    assert await async_setup_component(hass, DOMAIN, cfg)
    history_config = history.CONFIG_SCHEMA(
        { history.DOMAIN: {
        } } )
    assert await async_setup_component(hass, history.DOMAIN, history_config)
    await async_setup_component(
        hass,
        http.DOMAIN,
        cfg )
    assert await async_setup_component(hass, "websocket_api", {})
    
    #hass.states.async_set('alert2.d_nn', 'off')
    #await async_wait_recording_done(hass)

    #        {http.DOMAIN: {http.CONF_SERVER_PORT: 50005}},  )
    cfg = { 'alert2': {} }
    assert await async_setup_component(hass, DOMAIN, cfg)
    jsTestdir = str(Path(__file__).parent / "frontend")
    jsDir = str(Path(__file__).parent.parent / "custom_components" / "alert2" / "frontend")
    _LOGGER.info(f'---------{jsDir}')
    #envJsdir = os.environ.get('JTEST_JS_DIR')
    #if isinstance(envJsdir, str) and len(envJsdir) > 0:
    #    jsdir = envJsdir
    await hass.http.async_register_static_paths([ http.StaticPathConfig('/jtest', jsTestdir, False)])
    await hass.http.async_register_static_paths([ http.StaticPathConfig('/js', jsDir, False)])
    genUser = await hass.auth.async_create_user('dummery server')
    # Override http/auth.py::auth_middleware authentication to say everything's authenticated.
    @middleware
    async def auth_middleware(request, handler):
        request[KEY_AUTHENTICATED] = True
        request[KEY_HASS_USER] = genUser
        return await handler(request)
    hass.http.app.middlewares.append(auth_middleware)
    hass.http.register_view(JTestView(hass, hass_storage, monkeypatch))
    #assert await async_setup_component(hass, "frontend", {})
    _LOGGER.info('test_server starting')
    #with async_start_setup(hass, integration="http", phase=SetupPhases.SETUP):
    #    _LOGGER.info(f'And hass.http.start is {hass.http.start}')
    #    await hass.http.start()
    await hass.async_start()
    await asyncio.sleep(1)
    store = await async_get_and_load_store(hass)
    await store.async_promote_pending()
    assert hass.http._server and hass.http.runner, f'does not look like http started. start() is {hass.http.start}. Make sure in pytest_homeassistant_custom_component/plugins.py you set autouse to False for disable_http_server'
    _LOGGER.info('test_server up and running.')
    async with done:
        await done.wait()

