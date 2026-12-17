#
# For instructions on how to run, see
#    https://github.com/redstone99/hass-alert2#testing
#
#from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
import os
import re
import sys
import asyncio
import logging
import pytest
import datetime as rawdt
_LOGGER = logging.getLogger(None) # get root logger
if os.environ.get('JTESTDIR'):
    sys.path.insert(0, os.environ['JTESTDIR'])
from custom_components.alert2 import (DOMAIN, Alert2Data)
import custom_components.alert2 as alert2
import custom_components.alert2.entities as a2Entities
import custom_components.alert2.ui as a2Ui
from custom_components.alert2.util import (     GENERATOR_DOMAIN, PersistantNotificationHelper )
from homeassistant.util import json as json_util
from homeassistant.helpers import json as json_helper
from   homeassistant.helpers import template as template_helper
from homeassistant import config as conf_util
import homeassistant.components.websocket_api as wsapi
import homeassistant.util.dt as dt
import homeassistant.helpers.entity_registry as er
import pycares

a2Ui.SAVE_DELAY = 0
alert2.gGcDelaySecs = 0.1

# Pycares starts a forever thread that pytest_homeassistant_custom_component thinks is a lingering thread so its verify_cleanup complains about.  To hack around, we start the forever thread early
# More recent pycares seems to not have this anymore
# pycares._shutdown_manager.start()

# Make sure at end of each test there are no extra notifications we haven't processed
@pytest.fixture(autouse=True)
async def auto_check_empty_calls(hass, service_calls):
    yield
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield
    
async def setAndWait(hass, eid, state): 
    hass.states.async_set(eid, state)
    await asyncio.sleep(0.05)
    await hass.async_block_till_done()

async def startAndTpost(hass, service_calls, hass_client, cfg, noErrors=True):
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    if noErrors:
        assert service_calls.isEmpty()
    client = await hass_client()
    async def tpost(url, adict):
        resp = await client.post(url, json=adict)
        assert resp.status == 200
        rez = await resp.json()
        await hass.async_block_till_done()
        return rez
    gad = hass.data[DOMAIN]
    return (tpost, client, gad)

async def do_reload(cfg, hass, monkeypatch):
    async def fake_cfg(thass):
        return cfg
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    await asyncio.sleep(alert2.gGcDelaySecs + 0.1)
    
def getInitUiCfg():
    return { 'nextAlertUiId': 1,
             'defaults': {},
             'alertInfos': [],
             'topLevelOptions': {},
             'oneTime': {},
            }

async def test_defaults(hass, service_calls, hass_client, hass_storage):
    #cfg = { 'alert2' : { } }
    #(tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    #await hass.async_stop()
    #await hass.async_block_till_done()
    #await asyncio.sleep(0.3)
    
    cfg = { 'alert2' : {
        'defaults' : {
            'notifier' : 'n',
            'summary_notifier' : 'sn',
            'done_notifier' : 'dn',
            'reminder_frequency_mins': [3],
            'throttle_fires_per_mins': [1,2],
            'priority': 'medium',
            'supersede_debounce_secs': 4,
            'data': { 'a': 1 },
            'reminder_message': 'foo-reminder',
        },
        'alerts': [
            { 'domain': 'test', 'name': 't1', 'condition': 'off' }
        ],
        'skip_internal_errors': True,
        'notifier_startup_grace_secs': 4,
        'defer_startup_notifications': True,
    } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    # Test top-level flags were set
    assert hass.states.get('alert2.alert2_error') == None # skip_internal_errors
    cfga = cfg['alert2']
    assert gad.delayedNotifierMgr.notifier_startup_grace_secs == cfga['notifier_startup_grace_secs']
    assert gad.delayedNotifierMgr.defer_startup_notifications == cfga['defer_startup_notifications']
    t1 = gad.alerts['test']['t1']
    # and check all the defaults
    assert t1._notifier_list_template.template == cfga['defaults']['notifier']
    assert t1._summary_notifier.template == cfga['defaults']['summary_notifier']
    assert t1._done_notifier.template == cfga['defaults']['done_notifier']
    assert t1._reminder_message_template.template == cfga['defaults']['reminder_message']
    assert t1.reminder_frequency_mins == cfga['defaults']['reminder_frequency_mins']
    assert t1._supersede_debounce_secs == cfga['defaults']['supersede_debounce_secs']
    assert t1.movingSum.maxCount == cfga['defaults']['throttle_fires_per_mins'][0]
    assert t1.movingSum.intervalSecs == cfga['defaults']['throttle_fires_per_mins'][1]*60
    assert t1._data == cfga['defaults']['data']

    # Get defaults.   No UI changes so far
    resp = await client.post("/api/alert2/loadTopConfig", json={})
    assert resp.status == 200
    rez = await resp.json()
    topParams = [ 'skip_internal_errors', 'notifier_startup_grace_secs', 'defer_startup_notifications' ]
    for p in topParams:
        assert rez['rawYaml'][p] == cfga[p]
    for p in cfga['defaults'].keys():
        assert rez['rawYaml']['defaults'][p] == cfga['defaults'][p]
    assert rez['rawUi'] == {'defaults': {} }
    assert rez['raw'] == rez['rawYaml']

    # Try some bad requests
    resp = await client.post("/api/alert2/saveTopConfig", json={})
    assert resp.status == 400
    assert re.search('required key not provided', await resp.text())
    resp = await client.post("/api/alert2/saveTopConfig", json={'topConfig': { 'bad': 'dd' }})
    assert resp.status == 200
    rez = await resp.json()
    assert re.search('not a valid option at \'bad', rez['error'])

    # Check bad values for all parameters
    #
    # First skip_internal_errors
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': 'gg' }})
    assert re.search('invalid boolean value gg', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': [ 3 ] }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': True }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': 'on   ' }})
    assert not 'error' in rez
    assert rez['rawUi']['skip_internal_errors'] == 'on'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['skip_internal_errors'] == 'on'
    assert gad.topConfig['skip_internal_errors'] == True
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': 'off' }})
    assert gad.topConfig['skip_internal_errors'] == False
    # all values must be strings. for cv.boolean, that's fine, true/false work as expected
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'skip_internal_errors': 'true' }})
    assert rez['rawUi']['skip_internal_errors'] == 'true'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['skip_internal_errors'] == 'true'
    assert gad.topConfig['skip_internal_errors'] == True
    # empty things out
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { }})
    assert 'skip_internal_errors' not in hass_storage['alert2.storage']['data']['topLevelOptions']
    
    # notifier_startup_grace_secs
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'notifier_startup_grace_secs': 'gg' }})
    assert re.search('expected float', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'notifier_startup_grace_secs': 3 }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'notifier_startup_grace_secs': '3' }})
    assert rez['raw']['notifier_startup_grace_secs'] == '3'
    assert rez['rawUi']['notifier_startup_grace_secs'] == '3'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['notifier_startup_grace_secs'] == '3'
    assert gad.topConfig['notifier_startup_grace_secs'] == 3
 
    # defer_startup_notifications
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defer_startup_notifications': False }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defer_startup_notifications': 'false' }})
    assert rez['rawUi']['defer_startup_notifications'] == 'false'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['defer_startup_notifications'] == 'false'
    assert gad.topConfig['defer_startup_notifications'] == False
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defer_startup_notifications': 'foo' }})
    assert rez['rawUi']['defer_startup_notifications'] == 'foo'
    assert rez['raw']['defer_startup_notifications'] == 'foo'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['defer_startup_notifications'] == 'foo'
    assert gad.topConfig['defer_startup_notifications'] == ['foo']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defer_startup_notifications': '[  "foo"]' }})
    assert rez['rawUi']['defer_startup_notifications'] == '[  "foo"]'
    assert hass_storage['alert2.storage']['data']['topLevelOptions']['defer_startup_notifications'] == '[  "foo"]'
    assert gad.topConfig['defer_startup_notifications'] == ['foo']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defer_startup_notifications': 'foo,bar' }})
    assert re.search('invalid boolean value', rez['error'])
    
    # Now try the default fields
    #
    # notifier
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': '' }}})
    assert not 'notifier' in rez['rawUi']['defaults']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': 3 }}})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': 'foo2' }}})
    assert rez['rawUi']['defaults']['notifier'] == 'foo2'
    assert hass_storage['alert2.storage']['data']['defaults']['notifier'] == 'foo2'
    assert isinstance(gad.topConfig['defaults']['notifier'], template_helper.Template)
    # foo2,foo3 ends up being interpreted as a single "notifier" with a funny name here.
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': 'foo2,foo3' }}})
    assert isinstance(gad.topConfig['defaults']['notifier'], template_helper.Template)
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': '[foo4,foo5 ]' }}})
    assert rez['rawUi']['defaults']['notifier'] == '[foo4,foo5 ]'
    assert hass_storage['alert2.storage']['data']['defaults']['notifier'] == '[foo4,foo5 ]'
    assert gad.topConfig['defaults']['notifier'] == ['foo4', 'foo5']
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert rez['raw']['defaults']['notifier'] == ['foo4','foo5']
    assert rez['rawUi']['defaults']['notifier'] == '[foo4,foo5 ]'
    #    Clearing notifier should remove it from the rawUi cfg
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': { 'notifier': '' }}})
    assert not 'notifier' in rez['rawUi']['defaults']
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert not 'notifier' in rez['rawUi']['defaults']

    # summary_notifier
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'summary_notifier': False} }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'summary_notifier': 'false'} }})
    assert rez['rawUi']['defaults']['summary_notifier'] == 'false'
    assert hass_storage['alert2.storage']['data']['defaults']['summary_notifier'] == 'false'
    assert gad.topConfig['defaults']['summary_notifier'] == False
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'summary_notifier': 'ick'} }})
    assert rez['rawUi']['defaults']['summary_notifier'] == 'ick'
    assert isinstance(gad.topConfig['defaults']['summary_notifier'], template_helper.Template)
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'summary_notifier': '[foo,bar ]'} }})
    assert rez['rawUi']['defaults']['summary_notifier'] == '[foo,bar ]'
    assert gad.topConfig['defaults']['summary_notifier'] == ['foo','bar']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'summary_notifier': '["foo","bar" ]'} }})
    assert rez['rawUi']['defaults']['summary_notifier'] == '["foo","bar" ]'
    assert gad.topConfig['defaults']['summary_notifier'] == ['foo','bar']

    # done_notifier
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'done_notifier': False} }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'done_notifier': 'false'} }})
    assert rez['rawUi']['defaults']['done_notifier'] == 'false'
    assert hass_storage['alert2.storage']['data']['defaults']['done_notifier'] == 'false'
    assert gad.topConfig['defaults']['done_notifier'] == False
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'done_notifier': 'ick'} }})
    assert rez['rawUi']['defaults']['done_notifier'] == 'ick'
    assert isinstance(gad.topConfig['defaults']['done_notifier'], template_helper.Template)
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'done_notifier': '[foo,bar ]'} }})
    assert rez['rawUi']['defaults']['done_notifier'] == '[foo,bar ]'
    assert gad.topConfig['defaults']['done_notifier'] == ['foo','bar']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'done_notifier': '["foo","bar" ]'} }})
    assert rez['rawUi']['defaults']['done_notifier'] == '["foo","bar" ]'
    assert gad.topConfig['defaults']['done_notifier'] == ['foo','bar']

    # reminder_message
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_message': False} }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_message': 'foo'} }})
    assert rez['rawUi']['defaults']['reminder_message'] == 'foo'
    assert hass_storage['alert2.storage']['data']['defaults']['reminder_message'] == 'foo'
    assert gad.rawTopConfig['defaults']['reminder_message'] == 'foo'
    assert gad.topConfig['defaults']['reminder_message'].template == 'foo'
    assert isinstance(gad.topConfig['defaults']['reminder_message'], template_helper.Template)

    # annotate_messages
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'annotate_messages': 'FAlse'} }})
    assert rez['rawUi']['defaults']['annotate_messages'] == 'FAlse'
    assert hass_storage['alert2.storage']['data']['defaults']['annotate_messages'] == 'FAlse'
    assert gad.topConfig['defaults']['annotate_messages'] == False

    # persistent_notifier_grouping
    if False:
        rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'persistent_notifier_grouping': 'collapse'} }})
        assert rez['rawUi']['defaults']['persistent_notifier_grouping'] == 'collapse'
        assert hass_storage['alert2.storage']['data']['defaults']['persistent_notifier_grouping'] == 'collapse'
        assert gad.topConfig['defaults']['persistent_notifier_grouping'] == PersistantNotificationHelper.Collapse

    # reminder_frequency_mins
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_frequency_mins': 3} }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_frequency_mins': '4'} }})
    assert rez['rawUi']['defaults']['reminder_frequency_mins'] == '4'
    assert hass_storage['alert2.storage']['data']['defaults']['reminder_frequency_mins'] == '4'
    assert gad.topConfig['defaults']['reminder_frequency_mins'] == [4]
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert rez['raw']['defaults']['reminder_frequency_mins'] == 4
    assert rez['rawUi']['defaults']['reminder_frequency_mins'] == '4'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_frequency_mins': '-4'} }})
    assert re.search('be at least 0.01', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_frequency_mins': '[5,6]'} }})
    assert rez['rawUi']['defaults']['reminder_frequency_mins'] == '[5,6]'
    assert hass_storage['alert2.storage']['data']['defaults']['reminder_frequency_mins'] == '[5,6]'
    assert gad.topConfig['defaults']['reminder_frequency_mins'] == [5,6]
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'reminder_frequency_mins': '["5","7"]'} }})
    assert rez['rawUi']['defaults']['reminder_frequency_mins'] == '["5","7"]'
    assert hass_storage['alert2.storage']['data']['defaults']['reminder_frequency_mins'] == '["5","7"]'
    assert gad.topConfig['defaults']['reminder_frequency_mins'] == [5,7]

    # supersede_debounce_secs
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'supersede_debounce_secs': 3} }})
    assert re.search('non-string value', rez['error'])
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'supersede_debounce_secs': '4'} }})
    assert rez['rawUi']['defaults']['supersede_debounce_secs'] == '4'
    assert hass_storage['alert2.storage']['data']['defaults']['supersede_debounce_secs'] == '4'
    assert gad.topConfig['defaults']['supersede_debounce_secs'] == 4
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert rez['raw']['defaults']['supersede_debounce_secs'] == '4'
    assert rez['rawUi']['defaults']['supersede_debounce_secs'] == '4'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'supersede_debounce_secs': '-4'} }})
    assert re.search('be at least 0', rez['error'])

    # throttle_fires_per_mins
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'throttle_fires_per_mins': ''} }})
    #   pick up the default val
    assert rez['raw']['defaults']['throttle_fires_per_mins'] == [1,2]
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'throttle_fires_per_mins': 'null'} }})
    assert rez['rawUi']['defaults']['throttle_fires_per_mins'] == 'null'
    assert hass_storage['alert2.storage']['data']['defaults']['throttle_fires_per_mins'] == 'null'
    assert rez['raw']['defaults']['throttle_fires_per_mins'] == None
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'throttle_fires_per_mins': '[3,5.2]'} }})
    assert rez['rawUi']['defaults']['throttle_fires_per_mins'] == '[3,5.2]'
    assert hass_storage['alert2.storage']['data']['defaults']['throttle_fires_per_mins'] == '[3,5.2]'
    assert rez['raw']['defaults']['throttle_fires_per_mins'] == [3, 5.2]

    # priority
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'priority': ''} }})
    #   pick up the default val
    assert rez['raw']['defaults']['priority'] == 'medium'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'priority': 'high'} }})
    assert rez['rawUi']['defaults']['priority'] == 'high'
    assert hass_storage['alert2.storage']['data']['defaults']['priority'] == 'high'
    assert rez['raw']['defaults']['priority'] == 'high'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'priority': 'foo'} }})
    assert re.search('must be one of', rez['error'])

    # icon
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'icon': ''} }})
    #   pick up the default val
    assert rez['raw']['defaults']['icon'] == 'mdi:alert'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'icon': 'a:b'} }})
    assert rez['rawUi']['defaults']['icon'] == 'a:b'
    assert hass_storage['alert2.storage']['data']['defaults']['icon'] == 'a:b'
    assert rez['raw']['defaults']['icon'] == 'a:b'
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'icon': 'xxx'} }})
    assert re.search('prefix:name', rez['error'])

    # data
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'data': "{ 'b': 2 }" } }})
    #   pick up the default val
    assert rez['raw']['defaults']['data'] == {'a': 1, 'b': 2}
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'data': "{ 'a': 3 }" }}})
    assert rez['rawUi']['defaults']['data'] == "{ 'a': 3 }"
    assert hass_storage['alert2.storage']['data']['defaults']['data'] == "{ 'a': 3 }"
    assert rez['raw']['defaults']['data'] == {"a": 3}
    # Try template string
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'data': "{{ { 'a': 5 } }}" }}})
    assert rez['rawUi']['defaults']['data'] == "{{ { 'a': 5 } }}"
    assert rez['raw']['defaults']['data'] == [ {'a': 1 }, "{{ { 'a': 5 } }}" ]
   
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': { 'defaults': {'data': 'xxx'} }})
    assert re.search('must be either a dict', rez['error'])

    
    ########################
    # Now try full save
    uiCfg = { 'defaults' : {
        'notifier' : 'n2',
        'summary_notifier' : 'sn2',
        'done_notifier' : 'dn2',
        'reminder_frequency_mins': '[4]',
        'throttle_fires_per_mins': '[1,3]',
        'priority': 'high',
        'icon': 'c:d',
        'data': '{"a":7}',
    },
              'skip_internal_errors': 'true',
              'notifier_startup_grace_secs': '5',
              'defer_startup_notifications': 'True',
             }
    expectedTopLevel = dict(uiCfg)
    del expectedTopLevel['defaults']
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': uiCfg })
    assert rez['rawUi'] == uiCfg
    assert hass_storage['alert2.storage']['data']['defaults'] == uiCfg['defaults']
    assert hass_storage['alert2.storage']['data']['topLevelOptions'] == expectedTopLevel
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert rez['rawUi'] == uiCfg
    # And remove all fields and make sure config shrinks down
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': {} })
    assert rez['rawUi'] == { 'defaults': {} }
    rez = await tpost("/api/alert2/loadTopConfig", {})
    assert rez['rawUi'] == { 'defaults': {} }
    
    
async def test_defaults2(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2' : {
        'defaults' : {
            'notifier' : 'n',                 # yaml comes through
            #'summary_notifier' : 'sn',   underderlying default comes through
            #'done_notifier'    : 'dn',   underderlying default comes through
            #'reminder_frequency_mins': [3], UI overrides base
            'throttle_fires_per_mins': [1,2],  # UI overrides yaml
            # 'priority' - underlying default comes through
            # 'icon' - underlying default comes through
            # supersede_debounce_secs: overridden
            'persistent_notifier_grouping': 'collapse',
            'reminder_message': 'rhappy',
            'data': '{{ {"a": 4} }}',
        },
        'alerts': [
            { 'domain': 'test', 'name': 't1', 'condition': 'off' }
        ],
        #'skip_internal_errors': True,   UI overrides base
        'notifier_startup_grace_secs': 4, # UI overrides yaml
        'defer_startup_notifications': True, # yaml comes through
    } }
    cfga = cfg['alert2']
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'defaults' : { 'reminder_frequency_mins': '[4]',
                                  'throttle_fires_per_mins': '[5,6]',
                                  'supersede_debounce_secs': '6',
                                  'data': "{'a': 3}",
                                 },
                   'topLevelOptions': {
                       'skip_internal_errors': 'true',
                       'notifier_startup_grace_secs': '7',
                   }
                  })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    
    # Test top-level flags were set
    assert hass.states.get('alert2.alert2_error') is None # skip_internal_errors
    cfga = cfg['alert2']
    assert gad.delayedNotifierMgr.notifier_startup_grace_secs == float(uiCfg['topLevelOptions']['notifier_startup_grace_secs'])
    assert gad.delayedNotifierMgr.defer_startup_notifications == cfga['defer_startup_notifications']
    t1 = gad.alerts['test']['t1']
    # and check all the defaults
    assert t1._notifier_list_template.template == cfga['defaults']['notifier']
    assert t1._summary_notifier == False
    assert t1._done_notifier == True
    assert t1.reminder_frequency_mins == [4] # uiCfg['defaults']['reminder_frequency_mins']
    assert t1.movingSum.maxCount == 5 # uiCfg['defaults']['throttle_fires_per_mins'][0]
    assert t1.movingSum.intervalSecs == 60*6 # uiCfg['defaults']['throttle_fires_per_mins'][1]*60
    assert t1._priority == 'low'
    assert t1._icon == 'mdi:alert'
    assert isinstance(t1._data, list) and len(t1._data) == 2
    assert t1._data[0].template == '{{ {"a": 4} }}'
    assert t1._data[1] == {'a': 3}
    assert t1._persistent_notifier_grouping == PersistantNotificationHelper.Collapse
    assert t1._reminder_message_template.template == cfga['defaults']['reminder_message']
    
    # Check how defaults are sent to UI
    rez = await tpost("/api/alert2/loadTopConfig", {})
    #_LOGGER.warning(rez)
    assert rez == {'rawYaml': {'defaults': {'reminder_frequency_mins': [60], 'notifier': 'n',
                                            'supersede_debounce_secs': 0.5,
                                            'summary_notifier': False, 'done_notifier': True, 'annotate_messages': True,
                                            'throttle_fires_per_mins': [1, 2], 'priority': 'low', 'icon':'mdi:alert',
                                            'persistent_notifier_grouping': PersistantNotificationHelper.Collapse,
                                            'reminder_message': 'rhappy',
                                            'data': '{{ {"a": 4} }}',
                                            },
                               'tracked': [{'domain': 'alert2', 'name': 'global_exception', 'throttle_fires_per_mins': [20, 60]}],
                               'skip_internal_errors': False, 'notifier_startup_grace_secs': 4,
                               'defer_startup_notifications': True},
                   'raw': {'defaults': {'reminder_frequency_mins': [4], 'notifier': 'n',
                                        'supersede_debounce_secs': '6',
                                        'summary_notifier': False, 'done_notifier': True, 'annotate_messages': True,
                                        'throttle_fires_per_mins': [5, 6], 'priority': 'low', 'icon':'mdi:alert',
                                        'persistent_notifier_grouping': PersistantNotificationHelper.Collapse,
                                        'reminder_message': 'rhappy',
                                        'data': ['{{ {"a": 4} }}', {'a': 3}] },
                           'tracked': [{'domain': 'alert2', 'name': 'global_exception', 'throttle_fires_per_mins': [20, 60]}],
                           'skip_internal_errors': 'true', 'notifier_startup_grace_secs': '7',
                           'defer_startup_notifications': True },
                   'rawUi': {'defaults': {'reminder_frequency_mins': '[4]',
                                          'supersede_debounce_secs': '6',
                                          'throttle_fires_per_mins': '[5,6]',
                                          'data': "{'a': 3}"},
                             'skip_internal_errors': 'true', 'notifier_startup_grace_secs': '7'}}


async def test_defaults3(hass, service_calls, hass_storage, hass_client, monkeypatch):
    # Test data inheritance
    #
    cfg = { 'alert2' : {
        'defaults' : { 'data': {'a': 3} },
        'alerts': [
            { 'domain': 'test', 'name': 't1', 'condition': 'off', 'data': { 'c': 5 } },
            { 'domain': 'test', 'name': 't2', 'condition': 'off', 'data': { 'b': 5 } },
            { 'domain': 'test', 'name': 't3', 'condition': 'off', 'data': { 'a': 5 } },
            { 'domain': 'test', 'name': 't4', 'condition': 'off' },
            { 'domain': 'test', 'name': 't5', 'condition': 'off', 'data': { 'a': 5, 'b': 6 } },
            { 'domain': 'test', 'name': 't6', 'condition': 'off', 'data': { 'a': 5, 'b': 6, 'c': 7 } },
        ] } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'defaults' : { 'data': "{'b': 4}" }  })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['test']['t1']._data == { 'a': 3, 'b': 4, 'c': 5 }
    assert gad.alerts['test']['t2']._data == { 'a': 3, 'b': 5 }
    assert gad.alerts['test']['t3']._data == { 'a': 5, 'b': 4 }
    assert gad.alerts['test']['t4']._data == { 'a': 3, 'b': 4 }
    assert gad.alerts['test']['t5']._data == { 'a': 5, 'b': 6 }
    assert gad.alerts['test']['t6']._data == { 'a': 5, 'b': 6, 'c': 7 }

    cfg = { 'alert2' : {
        'defaults' : { 'data': {'a': 8} },
        'alerts': [
            { 'domain': 'test', 'name': 't7', 'condition': 'off' },
            { 'domain': 'test', 'name': 't8', 'condition': 'off', 'data': { 'a': 10 } },
            { 'domain': 'test', 'name': 't9', 'condition': 'off', 'data': { 'b': 11 } },
        ] } }
    uiCfg = { 'defaults' : { 'data': "{'a': 9 }" }  }
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': uiCfg })
    assert rez['raw']
    async def fake_cfg(thass):
        return cfg
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    assert gad.alerts['test']['t7']._data == { 'a': 9 }
    assert gad.alerts['test']['t8']._data == { 'a': 10 }
    assert gad.alerts['test']['t9']._data == { 'a': 9, 'b': 11 }

    cfg = { 'alert2' : {
        'defaults' : { },
        'alerts': [
            { 'domain': 'test', 'name': 't10', 'condition': 'off' },
            { 'domain': 'test', 'name': 't11', 'condition': 'off', 'data': { 'a': '{{ 33 }}' } },
        ] } }
    uiCfg = { 'defaults' : { 'data': "{'a': 12 }" }  }
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': uiCfg })
    assert rez['raw']
    async def fake_cfg(thass):
        return cfg
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    service_calls.popNotifyEmpty('persistent_notification', 'One-time.*v1.16 changed the syntax')
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    assert gad.alerts['test']['t10']._data == { 'a': 12 }
    assert set(gad.alerts['test']['t11']._data.keys()) == set(['a'])
    assert gad.alerts['test']['t11']._data['a'].template == '{{ 33 }}'


# No UI config
async def test_migrate1(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['d']['t1']._supersede_debounce_secs == 5
# UI with a single alert
async def test_migrate2(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    uiCfg = { 'defaults' : { },
              'alerts': [
                  { 'domain': 'd', 'name': 't2', 'condition':'off' }
              ]
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['d']['t2']
# UI with two alerts
async def test_migrate2a(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    uiCfg = { 'defaults' : { },
              'alerts': [
                  { 'domain': 'd', 'name': 't2', 'condition':'off' },
                  { 'domain': 'd', 'name': 't3', 'condition':'off' }
              ]
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['d']['t2']
    assert set(gad.alerts['d'].keys()) == set([ 't1', 't2', 't3' ])
# UI with two alerts, no yaml alerts
async def test_migrate2b(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { }, } }
    uiCfg = { 'defaults' : { },
              'alerts': [
                  { 'domain': 'd', 'name': 't2', 'condition':'off' },
                  { 'domain': 'd', 'name': 't3', 'condition':'off' }
              ]
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['d']['t2']
    assert set(gad.alerts['d'].keys()) == set([ 't2', 't3' ])
    
# UI with single default
async def test_migrate3(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    uiCfg = { 'defaults' : { 'supersede_debounce_secs': '6'  },
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert gad.alerts['d']['t1']._supersede_debounce_secs == 6
    assert hass.states.get('alert2.alert2_error') is not None 
# UI with single top level
async def test_migrate4(hass, service_calls, hass_storage, hass_client, monkeypatch):
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    uiCfg = { #'defaults' : {  },
              'skip_internal_errors': 'true',
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert hass.states.get('alert2.alert2_error') == None # skip_internal_errors
# Bit of everything
async def test_migrate5(hass, service_calls, hass_storage, hass_client, monkeypatch):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2' : {
        'defaults' : { 'supersede_debounce_secs': 5 },
        'alerts': [
            { 'domain': 'd', 'name': 't1', 'condition': 'off' }
        ] } }
    uiCfg = { 'config': { 'defaults' : { 'supersede_debounce_secs': '6' },
                          'skip_internal_errors': 'true',
                          'alerts': [
                              { 'domain': 'test', 'name': 't2', 'condition': 'sensor.a', 'done_message': 'clear_notification' },
                          ],
                         },
              'oneTime': { 'set_annotate_messages_for_commands': dt.now().isoformat() },
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert hass.states.get('alert2.alert2_error') == None # skip_internal_errors
    assert gad.alerts['d']['t1']._supersede_debounce_secs == 6

    # No warning about using clear_notification without setting annotate_messages to False
    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 't2: turned on')
    await setAndWait(hass, "sensor.a", 'off')
    service_calls.popNotifyEmpty('persistent_notification', 't2.*clear_notification')

    
async def test_render_v(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {} }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    # notifier
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': 'null' })
    assert rez == { 'rez': [] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '' })
    assert rez == { 'rez': [] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': 'foo' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '"foo"' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '{{ "a" + notify_reason }}' })
    assert rez == { 'rez': ['aFire'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '{{ ["a"+"b", "c"] }}' })
    assert rez == { 'rez': ['ab', 'c'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '\'{{ "a"+"b"}}\'' })
    assert rez == { 'rez': ['ab'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '[aa,bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier', 'txt': '["aa",bb]' })
    assert rez == { 'rez': ['aa','bb'] }

    # summary_notifier
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': 'foo' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '"foo"' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '{{ "a"+notify_reason}}' })
    assert rez == { 'rez': ['aFire'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '{{ ["a"+"b", "c"] }}' })
    assert rez == { 'rez': ['ab', 'c'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '\'{{ "a"+"b"}}\'' })
    assert rez == { 'rez': ['ab'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '[aa,bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': '["aa",bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': 'false' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'summary_notifier', 'txt': 'on' })
    assert rez == { 'rez': True }

    # done_notifier
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': 'foo' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '"foo"' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '{{ "a"+notify_reason}}' })
    assert rez == { 'rez': ['aFire'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '{{ ["a"+"b", "c"] }}' })
    assert rez == { 'rez': ['ab', 'c'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '\'{{ "a"+"b"}}\'' })
    assert rez == { 'rez': ['ab'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '[aa,bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': '["aa",bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': 'false' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_notifier', 'txt': 'on' })
    assert rez == { 'rez': True }

    # annotate_messages
    rez = await tpost("/api/alert2/renderValue", {'name': 'annotate_messages', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'annotate_messages', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # persistent_notifier_grouping
    rez = await tpost("/api/alert2/renderValue", {'name': 'persistent_notifier_grouping', 'txt': 'separate' })
    assert rez == { 'rez': 'separate' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'persistent_notifier_grouping', 'txt': 'foo' })
    assert re.search('must be one of', rez['error'])

    # ack_required
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_required', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_required', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # ack_reminders_only
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminders_only', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminders_only', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # reminder_frequency_mins
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_frequency_mins', 'txt': '3' })
    assert rez == { 'rez': [3] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_frequency_mins', 'txt': '[3,4]' })
    assert rez == { 'rez': [3,4] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_frequency_mins', 'txt': '"[3,5]"' })
    assert re.search('expected float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_frequency_mins', 'txt': '-3' })
    assert re.search('must be at least', rez['error'])

    # exception_ignore_regexes
    rez = await tpost("/api/alert2/renderValue", {'name': 'exception_ignore_regexes', 'txt': 'xx' })
    assert rez == { 'rez': ['xx'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'exception_ignore_regexes', 'txt': '"xx"' })
    assert rez == { 'rez': ['xx'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'exception_ignore_regexes', 'txt': '[xx, yy]' })
    assert rez == { 'rez': ['xx','yy'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'exception_ignore_regexes', 'txt': '["xx"]' })
    assert rez == { 'rez': ['xx'] }

    # supersede_debounce_secs
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersede_debounce_secs', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersede_debounce_secs', 'txt': '-3' })
    assert re.search('must be at least', rez['error'])

    # throttle_fires_per_mins
    rez = await tpost("/api/alert2/renderValue", {'name': 'throttle_fires_per_mins', 'txt': '[2,4]' })
    assert rez == { 'rez': [2,4] }
    #    problem is that "1" is a string, not an int
    rez = await tpost("/api/alert2/renderValue", {'name': 'throttle_fires_per_mins', 'txt': '["1",4]' })
    assert re.search('expected int ', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'throttle_fires_per_mins', 'txt': 'null' })
    assert rez == { 'rez': None }
    rez = await tpost("/api/alert2/renderValue", {'name': 'throttle_fires_per_mins', 'txt': '[-3,4]' })
    assert re.search('value must be at least 1.0', rez['error'])

    # priority
    rez = await tpost("/api/alert2/renderValue", {'name': 'priority', 'txt': 'low' })
    assert rez == { 'rez': 'low' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'priority', 'txt': '{{ foo }}' })
    assert re.search('must be one of', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'priority', 'txt': '{{ foo }}', 'extraVars': { 'foo': 'medium' } })
    assert rez == { 'rez': 'medium' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'priority', 'txt': 'foo' })
    assert re.search('must be one of', rez['error'])
    
    # icon
    rez = await tpost("/api/alert2/renderValue", {'name': 'icon', 'txt': 'a:b' })
    assert rez == { 'rez': 'a:b' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'icon', 'txt': 'foo' })
    assert re.search('prefix:name', rez['error'])
    
    # friendly_name
    rez = await tpost("/api/alert2/renderValue", {'name': 'friendly_name', 'txt': 'joe  ' })
    assert rez == { 'rez': 'joe' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'friendly_name', 'txt': 'joe{' })
    assert rez == { 'rez': 'joe{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'friendly_name', 'txt': '{{ { "foo" }} ' })
    assert re.search('parse error', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'friendly_name', 'txt': '{{ "joe"+"sss" }}' })
    assert rez == { 'rez': 'joesss' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'friendly_name', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }
    
    # title
    rez = await tpost("/api/alert2/renderValue", {'name': 'title', 'txt': 'joe  ' })
    assert rez == { 'rez': 'joe' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'title', 'txt': 'joe{' })
    assert rez == { 'rez': 'joe{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'title', 'txt': '{{ "joe"+ notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'title', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # target
    rez = await tpost("/api/alert2/renderValue", {'name': 'target', 'txt': 'joe  ' })
    assert rez == { 'rez': 'joe' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'target', 'txt': 'joe{' })
    assert rez == { 'rez': 'joe{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'target', 'txt': '{{ "joe"+notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'target', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # data
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{ a: b, c: "d" }' })
    assert rez == { 'rez': { 'a': 'b', 'c': 'd' } }
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{ a: b, c: "{{ 3 }}" }' })
    assert rez == { 'rez': { 'a': 'b', 'c': '3' } }
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{{ { "a": 5 } }}' })
    assert rez == { 'rez': { 'a': 5 } }
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '"{ e:f}"' })
    assert re.search('must be either a dict', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{}' })
    assert rez == { 'rez': {} }
    uiCfg = { 'defaults' : { 'data': "{'a': 12 }" }  }
    rez = await tpost("/api/alert2/saveTopConfig", {'topConfig': uiCfg })
    assert rez['raw']
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{"b":13}' })
    assert rez == { 'rez': { 'a': 12, 'b': 13 } }
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{"a":14}' })
    assert rez == { 'rez': { 'a': 14 } }
    rez = await tpost("/api/alert2/renderValue", {'name': 'data', 'txt': '{{ {"a":15} }}' })
    assert rez == { 'rez': { 'a': 15 } }
    
    # display_msg
    rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': 'joe  ' })
    assert rez == { 'rez': 'joe' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': 'joe{' })
    assert rez == { 'rez': 'joe{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': 'null' })
    assert rez == { 'rez': None }
    #rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': '{{ none }}' })
    #assert rez == { 'rez': None }
    rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': '{{ "joe"+"sss" }}' })
    assert rez == { 'rez': 'joesss' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'display_msg', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # domain
    rez = await tpost("/api/alert2/renderValue", {'name': 'domain', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'domain', 'txt': '"bar' })
    assert rez == { 'rez': '"bar' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'domain', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # name
    rez = await tpost("/api/alert2/renderValue", {'name': 'name', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'name', 'txt': '"bar' })
    assert rez == { 'rez': '"bar' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'name', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # message
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': '{ "ick' })
    assert rez == { 'rez': '{ "ick' }
    #rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': '"bar"' })
    #assert rez == { 'rez': 'bar' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': '{{ "joe"+notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': 'foo-{{ trigger.event }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'message', 'txt': '{{ trigger }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])

    # done_message
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_message', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_message', 'txt': 'foo{' })
    assert rez == { 'rez': 'foo{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_message', 'txt': '{{ "joe"+notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'done_message', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ trigger.event == "foo" }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ trigger }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])
    
    # reminder_message
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_message', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_message', 'txt': 'foo{' })
    assert rez == { 'rez': 'foo{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_message', 'txt': '{{ "joe"+notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_message', 'txt': '{{ "joe"+ get_message() }}' })
    assert rez == { 'rez': 'joe[ message placeholder ]' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'reminder_message', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }
    
    # ack_reminder_message
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminder_message', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminder_message', 'txt': 'foo{' })
    assert rez == { 'rez': 'foo{' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminder_message', 'txt': '{{ "joe"+notify_reason }}' })
    assert rez == { 'rez': 'joeFire' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'ack_reminder_message', 'txt': '{{ "joe"+ggg }}' , 'extraVars': { 'ggg': 'yay' }})
    assert rez == { 'rez': 'joeyay' }

    # actions_on
    rez = await tpost("/api/alert2/renderValue", {'name': 'actions_on', 'txt':
            "{'actions':[ { 'action': 'alert2.ack_all' } ]}" })
    assert rez['rez']['actions'] == [ { 'action': 'alert2.ack_all' }] # config processing adds default other fields as well
    #assert rez == { 'rez': {'actions':[ { 'service': 'alert2.ack_all' }]}}
    rez = await tpost("/api/alert2/renderValue", {'name': 'actions_on', 'txt': "yes" })
    assert re.search("expected a mapping", rez['error'])
    
    # trigger
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger', 'txt': "[{'platform':'state','entity_id':'sensor.zz'}]" })
    assert rez == { 'rez': [{'platform':'state','entity_id':'sensor.zz'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger', 'txt': "[{'trigger':'template','value_template':'{{ true }}'}]" })
    assert rez == { 'rez': [{'platform':'template','value_template':'{{ true }}'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger', 'txt': "yes" })
    assert re.search("expected a mapping", rez['error'])

    # trigger_on
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_on', 'txt': "[{'platform':'state','entity_id':'sensor.zz'}]" })
    assert rez == { 'rez': [{'platform':'state','entity_id':'sensor.zz'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_on', 'txt': "[{'trigger':'template','value_template':'{{ true }}'}]" })
    assert rez == { 'rez': [{'platform':'template','value_template':'{{ true }}'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_on', 'txt': "yes" })
    assert re.search("expected a mapping", rez['error'])
    
    # trigger_off
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_off', 'txt': "[{'platform':'state','entity_id':'sensor.zz'}]" })
    assert rez == { 'rez': [{'platform':'state','entity_id':'sensor.zz'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_off', 'txt': "[{'trigger':'template','value_template':'{{ true }}'}]" })
    assert rez == { 'rez': [{'platform':'template','value_template':'{{ true }}'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'trigger_off', 'txt': "yes" })
    assert re.search("expected a mapping", rez['error'])
    
    # condition
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': 'on' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ "n" + "o" }}' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ 3 > xx }}' })
    assert re.search('is undefined', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ ggg }}' , 'extraVars': { 'ggg': 'yes' }})
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ ggg }}' , 'extraVars': { 'ggg': 'no' }})
    assert rez == { 'rez': False }
    await setAndWait(hass, 'sensor.a', 'on')
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': 'sensor.a' })
    assert rez == { 'rez': True }
    await setAndWait(hass, 'sensor.a', 'off')
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': 'sensor.a' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ trigger.event == "foo" }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition', 'txt': '{{ trigger }}' })
    assert re.search('not smart enough to simulate references to', rez['error'])

    # condition_on
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_on', 'txt': 'on' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_on', 'txt': '{{ "n" + "o" }}' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_on', 'txt': '{{ ggg }}' , 'extraVars': { 'ggg': 'yes' }})
    assert rez == { 'rez': True }

    # condition_off
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_off', 'txt': 'on' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_off', 'txt': '{{ "n" + "o" }}' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'condition_off', 'txt': '{{ ggg }}' , 'extraVars': { 'ggg': 'yes' }})
    assert rez == { 'rez': True }

    # early_start
    rez = await tpost("/api/alert2/renderValue", {'name': 'early_start', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'early_start', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # threshold: value
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.value', 'txt': 'foo' })
    assert re.search('not a float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.value', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.value', 'txt': '"3"' })
    assert re.search('float template is neither', rez['error'])
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.value', 'txt': '{{ 5+6 }}' })
    assert rez == { 'rez': 11 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.value', 'txt': '{{ 5 + ggg }}' , 'extraVars': { 'ggg': 7 }})
    assert rez == { 'rez': 12 }

    # threshold: hysteresis
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.hysteresis', 'txt': 'foo' })
    assert re.search('not a float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.hysteresis', 'txt': '-3' })
    assert re.search('must be > 0', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.hysteresis', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.hysteresis', 'txt': '"3"' })
    assert re.search('float template is neither', rez['error'])
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.hysteresis', 'txt': '{{ 5+6 }}' })
    assert rez == { 'rez': 11 }
    #assert re.search('expected float', rez['error'])

    # threshold: minimum
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.minimum', 'txt': 'foo' })
    assert re.search('not a float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.minimum', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.minimum', 'txt': '"3"' })
    assert re.search('float template is neither', rez['error'])
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.minimum', 'txt': '{{ 5+6 }}' })
    assert rez == { 'rez': 11 }
    #assert re.search('expected float', rez['error'])

    # threshold: maximum
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.maximum', 'txt': 'foo' })
    assert re.search('not a float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.maximum', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.maximum', 'txt': '"3"' })
    assert re.search('float template is neither', rez['error'])
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'threshold.maximum', 'txt': '{{ 5+6 }}' })
    assert rez == { 'rez': 11 }
    #assert re.search('expected float', rez['error'])

    # manual_off
    rez = await tpost("/api/alert2/renderValue", {'name': 'manual_off', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'manual_off', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # manual_on
    rez = await tpost("/api/alert2/renderValue", {'name': 'manual_on', 'txt': 'yes' })
    assert rez == { 'rez': True }
    rez = await tpost("/api/alert2/renderValue", {'name': 'manual_on', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # delay_on_secs
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': 'foo' })
    assert re.search('not a float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '-3' })
    assert re.search('float must be', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '3' })
    assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '"3"' })
    assert re.search('float template is neither', rez['error'])
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '{{ 5+6 }}' })
    assert rez == { 'rez': 11 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '{{ 5+6 }}', 'extraVars': { 'foo': 3} })
    assert rez == { 'rez': 11 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'delay_on_secs', 'txt': '{{ foo }}', 'extraVars': { 'foo': 12} })
    assert rez == { 'rez': 12 }
    
    # generator_name
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator_name', 'txt': 'foo' })
    assert rez == { 'rez': 'foo' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator_name', 'txt': '"bar"' })
    assert re.search('Illegal characters', rez['error'])
    #assert rez == { 'rez': 'bar' }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator_name', 'txt': '{{"bar"}}' })
    assert re.search('Illegal characters', rez['error'])

    # generator
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': 'foo' })
    assert rez == { 'rez': {'list': ['foo'], 'len': 1, 'firstElemVars': {'genRaw': 'foo', 'genElem': 'foo', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '[5,6]' })
    assert rez == { 'rez': {'list': [5,6], 'len': 2, 'firstElemVars': {'genRaw': 5, 'genElem': 5, 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '"fooz"' })
    assert rez == { 'rez': {'list': ['fooz'], 'len': 1, 'firstElemVars': {'genRaw': 'fooz', 'genElem': 'fooz', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '{{ "a"+"b"}}' })
    assert rez == { 'rez': {'list': ['ab'], 'len': 1, 'firstElemVars': {'genRaw': 'ab', 'genElem': 'ab', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '{{ ["a"+"b", "c"] }}' })
    assert rez == { 'rez': {'list': ['ab','c'], 'len': 2, 'firstElemVars': {'genRaw': 'ab', 'genElem': 'ab', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '\'{{ "a"+"b"}}\'' })
    assert rez == { 'rez': {'list': ['ab'], 'len': 1, 'firstElemVars': {'genRaw': 'ab', 'genElem': 'ab', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '[aa,bb]' })
    assert rez == { 'rez': {'list': ['aa','bb'], 'len': 2, 'firstElemVars': {'genRaw': 'aa', 'genElem': 'aa', 'genIdx': 0, 'genPrevDomainName': None}} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': '["aa",bb]' })
    assert rez == { 'rez': {'list': ['aa','bb'], 'len': 2, 'firstElemVars': {'genRaw': 'aa', 'genElem': 'aa', 'genIdx': 0, 'genPrevDomainName': None}} }
    await setAndWait(hass, 'sensor.ff', 'ick')
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': 'sensor.ff' })
    assert rez == { 'rez': {'list': ['sensor.ff'], 'len': 1, 'firstElemVars': {'genRaw': 'sensor.ff', 'genEntityId': 'sensor.ff', 'genIdx': 0, 'genPrevDomainName': None}} }
    await setAndWait(hass, 'sensor.ff2', 'ick2')
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': "{{ states.sensor|selectattr('entity_id', 'match', 'sensor.ff.*') | map(attribute='entity_id')|list }}" })
    assert rez == { 'rez': {'list': ['sensor.ff', 'sensor.ff2'], 'len': 2,
                            'firstElemVars': {'genRaw': 'sensor.ff', 'genEntityId': 'sensor.ff', 'genIdx': 0, 'genPrevDomainName': None }} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': "{{ states|entity_regex('sensor.(ff.*)')|list }}" })
    assert rez == { 'rez': {'list': [{'genEntityId':'sensor.ff', 'genGroups':['ff']},
                                     {'genEntityId':'sensor.ff2', 'genGroups':['ff2']}], 'len': 2,
                            'firstElemVars': {'genRaw': {'genEntityId':'sensor.ff', 'genGroups':['ff']}, 'genEntityId': 'sensor.ff', 'genGroups': ['ff'], 'genIdx': 0, 'genPrevDomainName': None }} }
    rez = await tpost("/api/alert2/renderValue", {'name': 'generator', 'txt': "{{ {'a':3, 'b':'ff' } }}"})
    _LOGGER.warning(rez)
    assert rez == { 'rez': {'list': [{'a':3, 'b':'ff' }], 'len': 1,
                            'firstElemVars': {'genRaw': {'a':3, 'b':'ff' }, 'a': 3, 'b': 'ff', 'genIdx': 0, 'genPrevDomainName': None }} }

    # supersedes
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '' })
    assert rez == { 'rez': None }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '[]' })
    assert rez == { 'rez': [] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ 3 > xx }}' })
    assert re.search('expected a mapping', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ 3 > xx }}', 'extraVars': {'z':3} })
    assert re.search('is undefined', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ {"domain":"x","name":"y"} }}', 'extraVars': {'z': 'yay'} })
    assert rez == { 'rez': [{ 'domain': 'x', 'name': 'y'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{"domain":"x","name":"{{z}}"}', 'extraVars': {'z': 'yay'} })
    assert rez == { 'rez': [{ 'domain': 'x', 'name': 'yay'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{domain: x, name: "{{z}}"}', 'extraVars': {'z': 'yay'} })
    assert rez == { 'rez': [{ 'domain': 'x', 'name': 'yay'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{"domain":"x","name":"{{ \'y2\' }}"}', 'extraVars': { 'x': 22 } })
    assert rez == { 'rez': [{ 'domain': 'x', 'name': 'y2'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ [ {"domain":"x","name":"y"} ] }}', 'extraVars': { 'x': 22 } })
    assert rez == { 'rez': [ { 'domain': 'x', 'name': 'y'} ] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ {"domain":"x","name":"y"} }}', 'extraVars': { 'x': 22 } })
    assert rez == { 'rez': [{ 'domain': 'x', 'name': 'y'}] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '{{ {"domainzz":"x","name":"y"} }}', 'extraVars': { 'x': 22 } })
    assert re.search('not a valid option', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '[ { "foo":3 } ]' })
    assert re.search('not a valid option', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '[ { "domain":"d","name":"x" } ]' })
    assert rez == { 'rez': [ { 'domain':'d', 'name':'x' } ] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'supersedes', 'txt': '[ { "domain":"d","name":"x" },{ "domain":"d","name":"x2" } ]' })
    assert rez == { 'rez': [ { 'domain':'d', 'name':'x' },{ 'domain':'d', 'name':'x2' } ] }
    
    # skip_internal_errors
    rez = await tpost("/api/alert2/renderValue", {'name': 'skip_internal_errors', 'txt': 'no' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'skip_internal_errors', 'txt': '{{ true }}' })
    assert re.search('invalid boolean value', rez['error'])

    # notifier_startup_grace_secs
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier_startup_grace_secs', 'txt': 'foo' })
    assert re.search('expected float', rez['error'])
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier_startup_grace_secs', 'txt': '3' })
    assert rez == { 'rez': 3 }
    #rez = await tpost("/api/alert2/renderValue", {'name': 'notifier_startup_grace_secs', 'txt': '"3"' })
    #assert rez == { 'rez': 3 }
    rez = await tpost("/api/alert2/renderValue", {'name': 'notifier_startup_grace_secs', 'txt': '{{ 5+6 }}' })
    assert re.search('expected float', rez['error'])

    # defer_startup_notifications
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': 'foo' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': '"foo"' })
    assert rez == { 'rez': ['foo'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': '[aa,bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': '["aa",bb]' })
    assert rez == { 'rez': ['aa','bb'] }
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': 'false' })
    assert rez == { 'rez': False }
    rez = await tpost("/api/alert2/renderValue", {'name': 'defer_startup_notifications', 'txt': 'on' })
    assert rez == { 'rez': True }


    
    
async def test_validate(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {} }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    # condition alert
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n', 'condition':'on' } })
    assert rez == {}
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n', 'condition':'on',
                                                                'throttle_fires_per_mins':'[3,4]' } })
    assert rez == {}
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n', 'condition':'on',
                                                                'threshold': { 'value': '4', 'hysteresis': '5', 'minimum': '6' } }})
    assert rez == {}
    
    # generator
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n',
                                                                'generator': 'foo' } })
    assert re.search('Must specify either condition', rez['error'])
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n', 'condition':'on',
                                                                'generator': 'foo', 'generator_name': 'ick' } })
    assert rez == {}

    # event alert
    rez = await tpost("/api/alert2/manageAlert", {'validate': { 'domain':'d', 'name':'n', 'condition':'on',
                                                                'trigger': "[{'platform':'state','entity_id':'sensor.zz'}]" } })
    assert rez == {}


async def test_create(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {} }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    await setAndWait(hass, 'sensor.a', 'off')
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    assert rez == { 'uiId': 1 }
    n1 = gad.alerts['d']['n1']
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert hass_storage['alert2.storage']['data']['alertInfos'][0]['uiId'] == 1
    assert hass_storage['alert2.storage']['data']['alertInfos'][0]['cfg']['name'] == 'n1'
    assert service_calls.isEmpty()
    await setAndWait(hass, 'sensor.a', 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    await setAndWait(hass, 'sensor.a', 'off')
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned off')

    # Create dup should fail
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    assert re.search('already exists', rez['error'])
    # validation fails
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n2' } })
    assert re.search('Must specify', rez['error'])
    # bad delete
    resp = await client.post("/api/alert2/manageAlert", json={'delete': { 'domain':'d' } })
    assert resp.status == 400
    # delete nonexistent
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': 2 } })
    assert re.search('does not exist - can\'t delete', rez['error'])
    assert service_calls.isEmpty()

    # load
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId': 2 } })
    assert re.search('alert not found', rez['error'])
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId': 1 } })
    assert rez == {'condition': 'sensor.a', 'domain': 'd', 'name': 'n1'} 
    assert service_calls.isEmpty()
    
    # delete alert
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': 1 } })
    assert rez == {}
    assert gad.alerts == {}
    assert hass_storage['alert2.storage']['data']['alertInfos'] == []
    assert hass.states.get('alert2.d_n1') == None
    assert service_calls.isEmpty()

    # delete again should fail
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId': 1 } })
    assert re.search('alert not found', rez['error'])
    
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    assert rez == { 'uiId': 2 }
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n2', 'condition':'sensor.a' } })
    assert rez == { 'uiId': 3 }
    assert service_calls.isEmpty()
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert hass.states.get('alert2.d_n2').state == 'off'

    # Search
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'' } })
    assert rez == { 'results': [
        { 'uiId':2, 'domain':'d', 'name':'n1', 'id':'alert2.d_n1' },
        { 'uiId':3, 'domain':'d', 'name':'n2', 'id':'alert2.d_n2' }
    ]}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'d_n' } })
    assert rez == { 'results': [
        { 'uiId':2, 'domain':'d', 'name':'n1', 'id':'alert2.d_n1' },
        { 'uiId':3, 'domain':'d', 'name':'n2', 'id':'alert2.d_n2' }
    ]}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'alert2.d_n' } })
    assert rez == { 'results': [
        { 'uiId':2, 'domain':'d', 'name':'n1', 'id':'alert2.d_n1' },
        { 'uiId':3, 'domain':'d', 'name':'n2', 'id':'alert2.d_n2' }
    ]}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'d_n1' } })
    assert rez == { 'results': [
        { 'uiId':2, 'domain':'d', 'name':'n1', 'id':'alert2.d_n1' },
    ]}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'d_n2' } })
    assert rez == { 'results': [
        { 'uiId':3, 'domain':'d', 'name':'n2', 'id':'alert2.d_n2' },
    ]}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'d_n3' } })
    assert rez == { 'results': [] }
    
    # Update
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert hass.states.get('alert2.d_n2').state == 'off'
    # Redo an alert
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':2, 'cfg': {'domain':'d', 'name':'n1', 'condition':'off', 'delay_on_secs':'4', 'threshold': { 'value': '4', 'hysteresis': '5', 'minimum': '6' } } }})
    assert rez == {}
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n1').state == 'off'
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId': 2 } })
    assert rez == {'condition': 'off', 'domain': 'd', 'name': 'n1', 'delay_on_secs':'4',
                   'threshold': { 'value': '4', 'hysteresis': '5', 'minimum': '6' }}
    # delay_on_secs goes away when deleted
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':2, 'cfg': {'domain':'d', 'name':'n1', 'condition':'off',
                                                                                'threshold': { 'value': '4', 'hysteresis': '5', 'maximum': '6' }} }})
    assert rez == {}
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n1').state == 'off'
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId':2 } })
    assert rez == {'condition': 'off', 'domain': 'd', 'name': 'n1',
                   'threshold': { 'value': '4', 'hysteresis': '5', 'maximum': '6' }}
    # threshold also disappears
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':2, 'cfg': { 'domain':'d', 'name':'n1', 'condition':'false' }} })
    assert rez == {}
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n1').state == 'off'
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId':2 } })
    assert rez == {'condition': 'false', 'domain': 'd', 'name': 'n1' }
    
    # Refer to nonexisting alert
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':4, 'cfg': { 'domain':'d', 'name':'n3', 'condition':'off' } }})
    assert re.search('does not exist', rez['error'])

    # Can change alert ids via update
    # Here we replace n1 with n3
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':2, 'cfg': { 'domain':'d', 'name':'n3', 'condition':'off' } }})
    assert rez == {}
    assert set(gad.alerts['d'].keys()) == set([ 'n3', 'n2' ])
    assert hass.states.get('alert2.d_n1') == None
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'' } })
    assert rez == { 'results': [
        { 'uiId':2, 'domain':'d', 'name':'n3', 'id':'alert2.d_n3' },
        { 'uiId':3, 'domain':'d', 'name':'n2', 'id':'alert2.d_n2' }
    ]}
    
async def test_create2(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {} }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    await setAndWait(hass, 'sensor.a', 'off')

    # Create should do data prep
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n2', 'condition':'sensor.a',
                                                              'throttle_fires_per_mins': '[3,4]'} })
    assert rez == {'uiId':1}
    assert hass.states.get('alert2.d_n2').state == 'off'
    # Update should do data prep
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':1, 'cfg':{'domain':'d', 'name':'n2', 'condition':'sensor.a',
                                                                               'throttle_fires_per_mins': '[3,5]'} }})
    assert rez == {}
    assert hass.states.get('alert2.d_n2').state == 'off'
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId':1 } })
    assert rez == {}
    assert hass.states.get('alert2.d_n2') is None

    #######
    # try lifecycle ops with generators
    #
    rez = await tpost("/api/alert2/manageAlert", {'create':
            { 'domain':'d', 'name':'{{genElem}}', 'condition':'sensor.a', 'generator_name':'g1', 'generator': 'n5' } })
    assert rez == {'uiId':2}
    n5 = gad.alerts['d']['n5']
    g1 = gad.generators['g1']
    assert set(gad.alerts['d'].keys()) == set([ 'n5' ])
    assert hass.states.get('alert2.d_n5').state == 'off'
    assert hass.states.get('sensor.alert2generator_g1').state == '1'
    assert hass_storage['alert2.storage']['data']['alertInfos'][0]['cfg']['name'] == '{{genElem}}'
    assert service_calls.isEmpty()

    # try load
    rez = await tpost("/api/alert2/manageAlert", {'load': { 'uiId':2 } })
    assert rez == { 'domain':'d', 'name':'{{genElem}}', 'condition':'sensor.a', 'generator_name':'g1', 'generator': 'n5' }
    
    # same gen is duplicate
    rez = await tpost("/api/alert2/manageAlert", {'create':
            { 'domain':'d', 'name':'{{genElem}}2', 'condition':'sensor.a', 'generator_name':'g1', 'generator': 'n5' } })
    assert re.search('already exists', rez['error'])

    # Update to different name doesn't leave behind n5 entity from first generation
    rez = await tpost("/api/alert2/manageAlert", {'update':
                                                  { 'uiId':2, 'cfg':{'domain':'d', 'name':'{{genElem}}z', 'condition':'sensor.a', 'generator_name':'g1', 'generator': 'n5' } }})
    assert rez == {}
    await asyncio.sleep(alert2.gGcDelaySecs + 0.1)
    assert set(gad.alerts['d'].keys()) == set([ 'n5z' ])
    assert hass.states.get('alert2.d_n5') == None
    assert hass.states.get('alert2.d_n5z').state == 'off'

    # can't delete non-existent
    rez = await tpost("/api/alert2/manageAlert", {'update':
                                                  { 'uiId':3, 'cfg': {'domain':'d', 'name':'{{genElem}}z', 'condition':'sensor.a', 'generator_name':'g2', 'generator': 'n5' } }})
    assert re.search('does not exist', rez['error'])

    # delete generator removes alerts with it
    assert hass.states.get('sensor.alert2generator_g1').state == '1'
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId':2 } })
    assert rez == {}
    assert hass.states.get('sensor.alert2generator_g1') == None
    assert hass.states.get('alert2.d_n5z') == None
    assert gad.generators == {}
    assert gad.alerts == {}
    assert gad.uiMgr.alerts == []
    assert gad.uiMgr.storeData['alertInfos'] == []
    
async def test_create3(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {} }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    # create n1
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'off' } })
    assert rez == { 'uiId': 1 }
    n1 = gad.alerts['d']['n1']
    assert hass.states.get('alert2.d_n1').state == 'off'

    # do update that fails validate.  Alert should still exist
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':1, 'cfg': {'domain':'d', 'name':'n1', 'condition':'{{ick' } }})
    assert re.search('invalid template', rez['error'])
    n1 = gad.alerts['d']['n1']
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert len(gad.uiMgr.alerts) == 1
    assert gad.uiMgr.alerts[0]['ent']
    
async def test_bad1(hass, service_calls, hass_client, hass_storage, monkeypatch):
    # Alert has uiId too high
    cfg = { 'alert2' : { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'off' } }
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    await asyncio.sleep(0.05)
    gad = hass.data[DOMAIN]
    service_calls.popNotifyEmpty('persistent_notification', 'ui load maxUid')

async def test_bad2(hass, service_calls, hass_client, hass_storage, monkeypatch):
    # Alert has dup uiId 
    cfg = { 'alert2' : { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 3, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'off' } },
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n2', 'condition':'off' } }
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    await asyncio.sleep(0.05)
    gad = hass.data[DOMAIN]
    service_calls.popNotifyEmpty('persistent_notification', 'duplicate uiId')
    
async def test_reload(hass, service_calls, hass_client, hass_storage, monkeypatch):
    cfg = { 'alert2' : { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'off', 'throttle_fires_per_mins': '[3,4]' } }
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert set(gad.alerts['d'].keys()) == set([ 'n1' ])

    rez = await tpost("/api/alert2/manageAlert", {'create':
            { 'domain':'d', 'name':'n2', 'condition':'off', 'throttle_fires_per_mins': '[4,5]' } })
    assert rez == { 'uiId': 2 }
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert service_calls.isEmpty()

    async def fake_cfg(thass):
        return cfg
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    await asyncio.sleep(alert2.gGcDelaySecs + 0.1)
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])

async def test_reload2(hass, service_calls, hass_client, hass_storage, monkeypatch):
    cfg = { }
    uiCfg = getInitUiCfg()
    uiCfg.update({  'nextAlertUiId': 2, 'alertInfos': [
                 { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'off', 'throttle_fires_per_mins': '[3,4]' }},
              ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert hass.states.get('alert2.d_n1').state == 'off'
    assert set(gad.alerts['d'].keys()) == set([ 'n1' ])

    async def fake_cfg(thass):
        return cfg
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    await asyncio.sleep(alert2.gGcDelaySecs + 0.1)
    assert set(gad.alerts['d'].keys()) == set([ 'n1' ])

async def test_conflict1(hass, service_calls, hass_client, hass_storage):
    # Make sure UI alert can not overwrite a YAML alert.
    cfg = { 'alert2': {
        'alerts': [
            { 'domain': 'd', 'name': 'n1', 'condition':'off' },
            { 'domain': 'd', 'name': 'n2', 'condition':'off' }
        ] } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'on' } })
    assert re.search('Duplicate declaration.*name=n1', rez['error'])
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n1').state == 'off'

    rez = await tpost("/api/alert2/manageAlert", {'create': {
        'domain':'d', 'name':'{{genElem}}', 'condition':'on', 'generator_name': 'g1', 'generator': 'n2' } })
    assert rez == { 'uiId': 1 }
    service_calls.popNotifyEmpty('persistent_notification', 'Duplicate declaration.*name=n2')
    assert set(gad.alerts['d'].keys()) == set([ 'n1', 'n2' ])
    assert hass.states.get('alert2.d_n2').state == 'off'

    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':1, 'cfg': {'domain':'d', 'name':'n1', 'condition':'on' } }})
    assert re.search('Duplicate declaration', rez['error'])
    assert hass.states.get('alert2.d_n1').state == 'off'
    
async def test_conflict2(hass, service_calls, hass_client, hass_storage):
    # Make sure UI alert can not overwrite a YAML alert at startup
    cfg = { 'alert2': {
        'alerts': [
            { 'domain': 'd', 'name': 'n1', 'condition':'off' }
        ] } }
    uiCfg = getInitUiCfg()
    uiCfg.update({  'nextAlertUiId': 2, 'alertInfos': [
        {'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'on' } },
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg, noErrors=False)
    service_calls.popNotifyEmpty('persistent_notification', 'Duplicate declaration.*name=n1')
    n1 = gad.alerts['d']['n1']
    assert hass.states.get('alert2.d_n1').state == 'off'

    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str':'' } })
    assert rez == { 'results': [
        { 'uiId':1, 'domain':'d', 'name':'n1', 'id':'alert2.d_n1', 'failedToLoad': True },
    ]}

    
async def checkNoMsg(aclient):
    with pytest.raises(TimeoutError) as excinfo:
        async with asyncio.timeout(0.05):
            msg = await aclient.receive_json()
async def test_display_msg(hass, service_calls, hass_client, hass_ws_client, monkeypatch):
    async def getEvent(aclient, msg_id, rtxt):
        msg = await aclient.receive_json()
        await hass.async_block_till_done()
        assert service_calls.isEmpty()
        assert msg["id"] == msg_id
        assert msg["type"] == "event"
        result = msg["event"]['rendered']
        assert result == rtxt
                
    await setAndWait(hass, 'sensor.a', '')
    cfg = { 'alert2': {
        'alerts': [
            { 'domain': 'd', 'name': 'n2', 'condition':'off', 'display_msg': '{{ states("sensor.a") }}' },
            { 'domain': 'd', 'name': 'n3', 'condition':'off', 'display_msg': None },
        ]} }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    # HA hasn't started yet
    
    websocket_client2 = await hass_ws_client(hass)
    msg_id2 = 5
    await websocket_client2.send_json({ "id": msg_id2, "type": "alert2_watch_display_msg",
                                       'domain': 'd', 'name': 'n2' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    # Now get reply from server
    msg = await websocket_client2.receive_json()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    #_LOGGER.warning(f'first resp {msg}')
    assert msg["type"] == wsapi.TYPE_RESULT
    assert msg["success"], msg['error']
    assert msg["result"] is None
    await checkNoMsg(websocket_client2)

    # HA starts
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    # Should now get event
    await getEvent(websocket_client2, msg_id2, '')
    await checkNoMsg(websocket_client2)
    
    websocket_client = await hass_ws_client(hass)
    msg_id = 6
    await websocket_client.send_json({ "id": msg_id, "type": "alert2_watch_display_msg",
                                       'domain': 'd', 'name': 'n2' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    # Now get reply from server
    await getEvent(websocket_client, msg_id, '')
    
    async with asyncio.timeout(0.1):
        msg = await websocket_client.receive_json()
    assert msg["type"] == wsapi.TYPE_RESULT
    assert msg["success"], msg['error']
    assert msg["result"] is None
    # Should be no more messages
    await checkNoMsg(websocket_client)
    
    # Now if template changes, should get update msg
    await setAndWait(hass, 'sensor.a', 'bb')
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client, msg_id, 'bb')
    await checkNoMsg(websocket_client)
    # and check client2
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client2, msg_id2, 'bb')
    await checkNoMsg(websocket_client2)

    # Should get update msg even if empty
    await setAndWait(hass, 'sensor.a', '')
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client, msg_id, '')
    await checkNoMsg(websocket_client)
    # and check client2
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client2, msg_id2, '')
    await checkNoMsg(websocket_client2)

    # n3 has display_msg set to None, so should not get any updates
    websocket_client3 = await hass_ws_client(hass)
    msg_id3 = 7
    await websocket_client3.send_json({ "id": msg_id3, "type": "alert2_watch_display_msg",
                                       'domain': 'd', 'name': 'n3' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    async with asyncio.timeout(0.1):
        msg = await websocket_client3.receive_json()
    assert msg["type"] == wsapi.TYPE_RESULT
    assert msg['error']['code'] == 'no_display_msg'

    # Should be no more messages
    await checkNoMsg(websocket_client)
    await checkNoMsg(websocket_client2)

    # Now reload YAML, should get updated messages
    async def fake_cfg(thass):
        return cfg
    cfg['alert2']['alerts'][0]['display_msg'] = '{{ states("sensor.a") }}z'
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        _LOGGER.info(f'requesting reload')
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client, msg_id, 'z')
    await checkNoMsg(websocket_client)
    async with asyncio.timeout(0.1):
        await getEvent(websocket_client2, msg_id2, 'z')
    await checkNoMsg(websocket_client2)

    # Let's let one unsubscribe
    await websocket_client.close()
    await hass.async_block_till_done()
    await asyncio.sleep(0.05)
    assert service_calls.isEmpty()
    
    # Now reload again where display_msg doesn't exist anymore
    cfg['alert2']['alerts'][0]['display_msg'] = None
    with monkeypatch.context() as m:
        m.setattr(conf_util, 'async_hass_config_yaml', fake_cfg)
        await hass.services.async_call('alert2','reload', {})
        await hass.async_block_till_done()
    gad = hass.data[DOMAIN]
    assert gad.alerts['d']['n2']._display_msg_template == None
    async with asyncio.timeout(0.1):
        msg = await websocket_client2.receive_json()
        assert msg["type"] == wsapi.TYPE_RESULT
        assert msg['error']['code'] == 'no_display_msg'
    await checkNoMsg(websocket_client2)

    await websocket_client2.close()
    await websocket_client3.close()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    
async def test_display_msg2(hass, service_calls, hass_storage, caplog):
    # Check null values for display_msg and notifier and summary_notifier
    cfg = { 'alert2': { } }
    uiCfg = { 'defaults' : { },
              'alerts': [
                  { 'domain': 'd', 'name': 'n2', 'condition':'on', 'notifier': 'null', 'display_msg': 'null', 'message': 'happy' },
                  { 'domain': 'd', 'name': 'n5', 'condition':'sensor.b', 'notifier': 'null' },
                  { 'domain': 'd', 'name': 'n3', 'condition':'sensor.a', 'notifier': 'null', 'summary_notifier': 'yes' },
                  { 'domain': 'd', 'name': 'n4', 'condition':'sensor.a', 'summary_notifier': 'null' },
                  { 'domain': 'd', 'name': 'n6', 'condition':'off', 'done_notifier':'no' },
              ]
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    await setAndWait(hass, 'sensor.a', 'off')
    await setAndWait(hass, 'sensor.b', 'off')
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    await asyncio.sleep(0.05)
    gad = hass.data[DOMAIN]
    #assert service_calls.popNotifySearch('persistent_notification', 'n2', 'n2 turned on')
    assert service_calls.isEmpty()
    n2 = gad.alerts['d']['n2']
    n3 = gad.alerts['d']['n3']
    n4 = gad.alerts['d']['n4']
    n5 = gad.alerts['d']['n4']
    assert hass.states.get('alert2.d_n2').state == 'on'
    assert n2._display_msg_template is None
    assert 'Activity alert2.d_n2 turned on' in caplog.text
    assert 'd_n2: happy' in caplog.text
    await setAndWait(hass, 'sensor.b', 'on')
    assert hass.states.get('alert2.d_n5').state == 'on'
    assert 'Activity alert2.d_n5 turned on' in caplog.text
    assert 'd_n5: turned on' in caplog.text
    assert n4._summary_notifier == []
    assert n4._done_notifier == True
    assert gad.alerts['d']['n6']._done_notifier == False

    await setAndWait(hass, 'sensor.a', 'on')
    #await asyncio.sleep(0.05)
    assert 'Activity alert2.d_n3 turned on' in caplog.text
    assert 'd_n3: turned on' in caplog.text
    assert 'Activity alert2.d_n4 turned on' in caplog.text
    assert 'd_n4: turned on' in caplog.text
    #_LOGGER.info(service_calls.allCalls)
    service_calls.popNotifyEmpty('persistent_notification', 'n4: turned on')

    # Snooze n3 and n4
    now = rawdt.datetime.now(rawdt.timezone.utc)
    await hass.services.async_call('alert2','notification_control',
        {'entity_id': 'alert2.d_n3', 'enable': True, 'snooze_until': now + rawdt.timedelta(seconds=1) })
    await hass.services.async_call('alert2','notification_control',
        {'entity_id': 'alert2.d_n4', 'enable': True, 'snooze_until': now + rawdt.timedelta(seconds=1) })
    await hass.async_block_till_done()
    assert isinstance(n3.notification_control, rawdt.datetime)
    assert isinstance(n4.notification_control, rawdt.datetime)
    await setAndWait(hass, 'sensor.a', 'off')
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    assert 'Activity alert2.d_n3 turned off' in caplog.text
    assert 'Activity alert2.d_n4 turned off' in caplog.text
    await setAndWait(hass, 'sensor.a', 'on')
    await setAndWait(hass, 'sensor.a', 'off')
    assert service_calls.isEmpty()
    
    # snooze expires, should get no summary notifications
    await asyncio.sleep(2)
    assert n3.notification_control == a2Entities.NOTIFICATIONS_ENABLED
    assert n4.notification_control == a2Entities.NOTIFICATIONS_ENABLED
    assert service_calls.isEmpty()
    assert re.search('Summary: Alert2 d_n4: .*fired 1x', caplog.text)
    assert re.search('Summary: Alert2 d_n3: .*fired 1x', caplog.text)

async def test_display_msg3(hass, service_calls, hass_ws_client):
    #xx = logging.getLogger('alert2')
    #xx.setLevel(logging.DEBUG)
    #xx = logging.getLogger(None) # get root logger
    #xx.setLevel(logging.DEBUG)


    # Purpose is to both test an event alert
    # and to check subscribing to more than one entity over a single websocket connection
    #
    async def getEvent(aclient, msg_id, rtxt):
        msg = await aclient.receive_json()
        await hass.async_block_till_done()
        assert service_calls.isEmpty()
        _LOGGER.info(f'in getEvent, got {msg}')
        assert msg["id"] == msg_id
        assert msg["type"] == "event"
        result = msg["event"]['rendered']
        assert result == rtxt
    async def getResult(aclient, msg_id, result='bogus'):
        async with asyncio.timeout(0.1):
            msg = await aclient.receive_json()
        await hass.async_block_till_done()
        assert service_calls.isEmpty()
        _LOGGER.info(f'in getResult, got {msg}')
        assert msg['id'] == msg_id
        assert msg["type"] == wsapi.TYPE_RESULT
        assert msg["success"], msg['error']
        assert msg["result"] is None
        
    await setAndWait(hass, 'sensor.a1', 'foo')
    await setAndWait(hass, 'sensor.a2', 'foo2')
    await setAndWait(hass, 'sensor.b', '')
    await setAndWait(hass, 'sensor.n3', 'off')
    cfg = { 'alert2': {
        'alerts': [
            { 'domain': 'd', 'name': 'n1', 'condition':'off', 'display_msg': '{{ states("sensor.a1") }}' },
            { 'domain': 'd', 'name': 'n2', 'trigger': [{'platform':'state','entity_id':'sensor.b'}], 'display_msg': '{{ states("sensor.a2") }}' },
            # Try a display_msg that references alert_entity_id
            { 'domain': 'd', 'name': 'n3', 'condition':'sensor.n3', 'friendly_name': 'dd_fn3',
              'display_msg': '{% if is_state(alert_entity_id, "on") %}ch-on{% else %}{{ "zz" }}{% endif %}', },
        ]} }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    n1 = gad.alerts['d']['n1']
    n2 = gad.tracked['d']['n2']
    
    wsc = await hass_ws_client(hass)
    msg_id = 1
    await wsc.send_json({ "id": msg_id, "type": "alert2_watch_display_msg",
                          'domain': 'd', 'name': 'n1' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    await getEvent(wsc, msg_id, 'foo')
    await getResult(wsc, msg_id, None)
    await checkNoMsg(wsc)

    msg_id2 = 2
    await wsc.send_json({ "id": msg_id2, "type": "alert2_watch_display_msg",
                          'domain': 'd', 'name': 'n2' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    await getEvent(wsc, msg_id2, 'foo2')
    await getResult(wsc, msg_id2, None)
    await checkNoMsg(wsc)

    await setAndWait(hass, 'sensor.a1', 'z')
    await getEvent(wsc, msg_id, 'z')
    await checkNoMsg(wsc)
    
    await setAndWait(hass, 'sensor.a2', 'z2')
    await getEvent(wsc, msg_id2, 'z2')
    await checkNoMsg(wsc)

    _LOGGER.info('-----------------------------------------')
    
    msg_id3 = 3
    await wsc.send_json({ "id": msg_id3, "type": "alert2_watch_display_msg",
                          'domain': 'd', 'name': 'n3' } )
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    await getEvent(wsc, msg_id3, 'zz')
    await getResult(wsc, msg_id3, None)
    await checkNoMsg(wsc)
    assert service_calls.isEmpty()

    await setAndWait(hass, 'sensor.n3', 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'n3: turned on')
    await getEvent(wsc, msg_id3, 'ch-on')
    await checkNoMsg(wsc)

    await setAndWait(hass, 'sensor.n3', 'off')
    service_calls.popNotifyEmpty('persistent_notification', 'n3: turned off')
    await getEvent(wsc, msg_id3, 'zz')
    await checkNoMsg(wsc)

    await setAndWait(hass, 'sensor.n3', 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'n3: turned on')
    await getEvent(wsc, msg_id3, 'ch-on')
    await checkNoMsg(wsc)

    await setAndWait(hass, 'sensor.n3', 'off')
    service_calls.popNotifyEmpty('persistent_notification', 'n3: turned off')
    await getEvent(wsc, msg_id3, 'zz')
    await checkNoMsg(wsc)

    await setAndWait(hass, 'sensor.n3', 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'n3: turned on')
    await getEvent(wsc, msg_id3, 'ch-on')
    await checkNoMsg(wsc)

    await asyncio.sleep(0.5)
    
async def test_event(hass, service_calls, hass_client, hass_storage):
    cfg = { 'alert2': {
        'alerts': [
        ] } }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    await setAndWait(hass, 'sensor.a', 'off')
    rez = await tpost("/api/alert2/manageAlert", {'create': {
        'domain':'d', 'name':'n1', 'trigger': "[{'platform':'state','entity_id':'sensor.a'}]" } })
    assert rez == { 'uiId': 1 }
    assert service_calls.isEmpty()
    n1 = gad.tracked['d']['n1']

    await setAndWait(hass, 'sensor.a', 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'Alert2 d_n1')

async def test_uicfg(hass, service_calls, hass_storage):
    # Check null values for display_msg
    cfg = { 'alert2': { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 3, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'off', 'priority': '{{ ["high"][genIdx]}}',
                    'delay_on_secs': '{{ [33][genIdx] }}',
                    'generator': 'hh', 'generator_name': 'g1' } },
        { 'uiId': 2, 'cfg': { 'domain': 'd', 'name': 'n2', 'condition':'off', 'supersedes': '{ "domain": "d", "name":"{{genElem}}" }', 'generator': 'hh', 'generator_name': 'g2' } },
              ]
             })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    assert gad.alerts['d']['n1']._priority == 'high'
    assert gad.alerts['d']['n1'].delay_on_secs == 33

    assert gad.supersedeMgr.supersedesMap == {
        ('d','n1'): set( ),
        ('d','n2'): set( [ ('d','hh') ] ),
    }
    
async def test_supersede(hass, service_calls, hass_storage):
    # Test that supersedes is flexible wrt to quoting
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'd', 'name': 'n1', 'condition': 'off'},
        ] }}
    uiCfg = { 'defaults' : { },
              'alerts': [
                  { 'domain': 'd', 'name': 'n18','supersedes': "{ x: 3 }", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n17','supersedes': "null", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n16','supersedes': "{{ [{ \"domain\": \"d\", \"name\": genElem }] }}", 'generator_name':'g8','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n15','supersedes': "{{ [{ 'domain': 'd', 'name': genElem }] }}", 'generator_name':'g7','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n14','supersedes': "[{ domain: d, name: '{{ genElem }}' }]", 'generator_name':'g6','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n13','supersedes': "{ 'domain': \"d\", 'name': '{{ genElem }}' }", 'generator_name':'g5','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n12','supersedes': "{ 'domain': 'd', 'name': '{{ genElem }}' }", 'generator_name':'g4','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n11','supersedes': "{ domain: 'd', name: '{{ genElem }}' }", 'generator_name':'g3','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n10','supersedes': "[{ domain: d, name: '{{ genElem }}' }]", 'generator_name':'g2','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n9','supersedes': "{ domain: d, name: '{{ genElem }}' }", 'generator_name':'g1','generator': "['n1']", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n8','supersedes': "[{  \"domain\": \"d\", \"name\": \"n1\" }]", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n7','supersedes': "[{  'domain': 'd', 'name': 'n1' }]", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n6','supersedes': "[{  domain: \"d\", name: \"n1\" }]", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n5','supersedes': "[{  domain: 'd', name: 'n1' }]", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n4','supersedes': "[{  domain: d, name: n1 }]", 'condition': 'off' },
                  { 'domain': 'd', 'name': 'n3','supersedes': "{  domain: d, name: n1 }", 'condition': 'off' },
              ]
             }
    hass_storage['alert2.storage'] = { 'version': 1, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': { 'config': uiCfg } }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    service_calls.popNotifyEmpty('persistent_notification', 'not a valid option')
    gad = hass.data[DOMAIN]
    #_LOGGER.info(set(gad.alerts['d'].keys()))
    assert gad.supersedeMgr.supersedesMap == {
        ('d','n17'): set( ),
        ('d','n16'): set( [ ('d','n1') ] ),
        ('d','n15'): set( [ ('d','n1') ] ),
        ('d','n14'): set( [ ('d','n1') ] ),
        ('d','n13'): set( [ ('d','n1') ] ),
        ('d','n12'): set( [ ('d','n1') ] ),
        ('d','n11'): set( [ ('d','n1') ] ),
        ('d','n10'): set( [ ('d','n1') ] ),
        ('d','n9'): set( [ ('d','n1') ] ),
        ('d','n8'): set( [ ('d','n1') ] ),
        ('d','n7'): set( [ ('d','n1') ] ),
        ('d','n6'): set( [ ('d','n1') ] ),
        ('d','n5'): set( [ ('d','n1') ] ),
        ('d','n4'): set( [ ('d','n1') ] ),
        ('d','n3'): set( [ ('d','n1') ] ),
        ('d','n1'): set( ),
    }
          

async def test_one_time(hass, service_calls, monkeypatch):
    # Test one-time warning message
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'test', 'name': 't1', 'condition': 'sensor.a', 'done_message': 'clear_notification' },
    ], } }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 't1: turned on')

    await setAndWait(hass, "sensor.a", 'off')
    service_calls.popNotifySearch('persistent_notification', 'annotate', '^Alert2 alert2_warning: Set annotate_m')
    service_calls.popNotifyEmpty('persistent_notification', 't1: clear_notification')
    
    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 't1: turned on')
    await setAndWait(hass, "sensor.a", 'off')
    service_calls.popNotifyEmpty('persistent_notification', 't1.*clear_')
    
async def test_one_time2(hass, service_calls, monkeypatch):
    # Test one-time warning message
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'test', 'name': 't1', 'condition': 'sensor.a', 'done_message': 'clear_notification' },
    ], 'tracked': [
        { 'domain': 'alert2', 'name': 'warning', 'annotate_messages': False },
    ]}}
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 't1: turned on')
    await setAndWait(hass, "sensor.a", 'off')
    service_calls.popNotifySearch('persistent_notification', 'annotate', '^Set annotate_m')
    service_calls.popNotifyEmpty('persistent_notification', 't1: clear_notification')
    
async def test_one_time3(hass, service_calls, hass_storage):
    # Test one-time warning message if happened on previous startup
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'test', 'name': 't1', 'condition': 'sensor.a', 'done_message': 'clear_notification' },
    ], } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'oneTime' : { 'set_annotate_messages_for_commands': dt.now().isoformat() }})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 't1: turned on')
    await setAndWait(hass, "sensor.a", 'off')
    service_calls.popNotifyEmpty('persistent_notification', 't1.*clear_notification')

async def test_unknown(hass, service_calls, hass_storage):
    # Test one-time warning message if happened on previous startup
    await setAndWait(hass, "sensor.foo", 'yes')
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'd', 'name': 'v', 'condition': '{{ states("sensor.foo") in ["unknown","unavailable"] }}', 'message': 'state became {{ states("sensor.foo") }}' },
        ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'tt', 'trigger':
                    "[{'platform':'state','entity_id':'sensor.foo','to': None},{'platform':'state','entity_id':'sensor.foo','to':'unavailable'}]" }},
        #"[{'platform':'state','entity_id':'sensor.foo','to':'unavailable'}]" },
    ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]

    # Poor man's unavailable hack.  TODO - create sensor with unique_id and remove it to get unavailable.
    await setAndWait(hass, "sensor.foo", 'unavailable')
    service_calls.popNotifySearch('persistent_notification', 'd_tt', 'd_tt')
    service_calls.popNotifyEmpty('persistent_notification', 'd_v: state became unavailable')
    assert hass.states.get('sensor.foo').state == 'unavailable'

    _LOGGER.info('setting sensor.foo to yes')
    await setAndWait(hass, "sensor.foo", 'yes')
    service_calls.popNotifySearch('persistent_notification', 'd_v', 'd_v: turned off')
    assert service_calls.isEmpty()
    
    # Now suppose sensor disappears, states(...) will be 'unknown'
    _LOGGER.info('removing sensor.foo')
    hass.states.async_remove('sensor.foo')
    assert hass.states.get('sensor.foo') == None
    await hass.async_block_till_done()
    await asyncio.sleep(0.05)
    service_calls.popNotifyEmpty('persistent_notification', 'd_v: state became unknown')

    # NOTE - the trigger won't fire. I can't figure out a way to get the trigger to fire when a sensor is unknown
    # actually, it'd probably fire with an all state trigger and a condition

async def test_internal(hass, service_calls, hass_client, hass_storage, monkeypatch):
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 4, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'alert2', 'name': 'warning', 'friendly_name': 'f1' }},
        { 'uiId': 2, 'cfg': { 'domain': 'alert2', 'name': 'error', 'friendly_name': 'f2' }},
        { 'uiId': 3, 'cfg': { 'domain': 'alert2', 'name': 'global_exception', 'friendly_name': 'f3' }},
              ]
                  })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert hass.states.get('alert2.alert2_error').attributes['friendly_name'] == 'f2'
    assert hass.states.get('alert2.alert2_warning').attributes['friendly_name'] == 'f1'
    assert hass.states.get('alert2.alert2_global_exception').attributes['friendly_name'] == 'f3'

    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': '' } } )
    assert rez == { 'results': [
        {'uiId': 1, 'id': 'alert2.alert2_warning', 'domain': 'alert2', 'name': 'warning'},
        {'uiId': 2, 'id': 'alert2.alert2_error', 'domain': 'alert2', 'name': 'error'},
        {'uiId': 3, 'id': 'alert2.alert2_global_exception', 'domain': 'alert2', 'name': 'global_exception'},
    ] }
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': 'glob' } } )
    assert rez == { 'results': [
        {'uiId': 3, 'id': 'alert2.alert2_global_exception', 'domain': 'alert2', 'name': 'global_exception'},
    ] }
    
    # Try updating
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':1, 'cfg': {
        'domain':'alert2', 'name':'warning', 'friendly_name': 'f1a' } }})
    assert rez == {}
    
    assert hass.states.get('alert2.alert2_warning').attributes['friendly_name'] == 'f1'
    await do_reload(cfg, hass, monkeypatch)
    assert hass.states.get('alert2.alert2_warning').attributes['friendly_name'] == 'f1a'
    
    # Delete tracked
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId':1 } })
    assert rez == {}
    await do_reload(cfg, hass, monkeypatch)
    assert hass.states.get('alert2.alert2_warning').attributes['friendly_name'] == 'alert2_warning'

    # Try create duplicate
    rez = await tpost("/api/alert2/manageAlert", {'create': {
        'domain':'alert2', 'name':'error', 'friendly_name': 'f2z' } })
    assert re.search('UI alert already exists', rez['error'])

    # Create warning again
    rez = await tpost("/api/alert2/manageAlert", {'create': {
        'domain':'alert2', 'name':'warning', 'friendly_name': 'f1b' } })
    assert rez == { 'uiId': 4 }
    await do_reload(cfg, hass, monkeypatch)
    assert hass.states.get('alert2.alert2_warning').attributes['friendly_name'] == 'f1b'
    
async def test_internal2(hass, service_calls, hass_storage, hass_client):
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [ ]}}
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    rez = await tpost("/api/alert2/manageAlert", {'create': {
        'domain':'alert2', 'name':'warning', 'notifier': "[ 4" } })
    assert re.search('parsing a flow sequence', rez['error'])
    assert service_calls.isEmpty()

async def test_internal3(hass, service_calls, hass_client, hass_storage, monkeypatch):
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [ ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'alert2', 'name': 'warning', 'condition': 'on' }},
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg, noErrors=False)
    service_calls.popNotifyEmpty('persistent_notification', 'not a valid value') # ugh, crappy error message

    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'alert2', 'name':'warning', 'condition': "off" } })
    assert re.search('not a valid value', rez['error'])

    
async def test_data(hass, service_calls, hass_storage):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2': { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'sensor.a',
                    'data': "{ 'actions': [ { 'action': 'foo', 'title': '{{ notify_reason }}' } ] }" } },
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'd_n1: turned on', extraFields={ 'data': { 'actions': [{ 'action': 'foo', 'title': 'Fire' }] } })

async def test_data2(hass, service_calls, hass_storage):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2': { 'defaults': { 'data': { 'a': 1 } } } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'defaults' : { 'data': '{{ { "b":2 } }}' },
                   'nextAlertUiId': 4, 'alertInfos': [
                       { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'sensor.a' }},
                       { 'uiId': 2, 'cfg': { 'domain': 'd', 'name': 'n2', 'condition':'sensor.a', 'data': "{ 'c': 3 }" }},
                       { 'uiId': 3, 'cfg': { 'domain': 'd', 'name': 'n3', 'condition':'sensor.a', 'data': '{{ { "d": 4 } }}' }},
              ]
                  })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifySearch('persistent_notification', 'n1', 'd_n1: turned on', extraFields={ 'data': { 'a':1,'b':2 }})
    service_calls.popNotifySearch('persistent_notification', 'n2', 'd_n2: turned on', extraFields={ 'data': { 'a':1,'b':2,'c':3 }})
    service_calls.popNotifySearch('persistent_notification', 'n3', 'd_n3: turned on', extraFields={ 'data': { 'a':1,'b':2,'d':4 }})
    assert service_calls.isEmpty()
async def test_data3(hass, service_calls, hass_storage):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2': { 'defaults': { 'data': '{{ { "a": 1 } }}' } } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'defaults' : { 'data': '{{ { "b":2 } }}' }, 'nextAlertUiId': 2,
                   'alertInfos': [
                       {'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'sensor.a', 'data': "{ 'c': 3 }" }},  ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifySearch('persistent_notification', 'n1', 'd_n1: turned on', extraFields={ 'data': { 'a':1,'b':2,'c':3 }})
    assert service_calls.isEmpty()
async def test_data4(hass, service_calls, hass_storage):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2': { 'defaults': { 'data': { 'a': 1 } } } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'defaults' : { 'data': "{ 'b':2 }" }, 'nextAlertUiId': 3,
                   'alertInfos': [
                       {'uiId':1,'cfg':{ 'domain': 'd', 'name': 'n1', 'condition':'sensor.a', 'data': "{ 'c': 3 }" }}, 
                       {'uiId':2,'cfg':{ 'domain': 'd', 'name': 'n2', 'condition':'sensor.a', 'data': "{{ { 'c': 3 } }}" }},  ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifySearch('persistent_notification', 'n1', 'd_n1: turned on', extraFields={ 'data': { 'a':1,'b':2,'c':3 }})
    service_calls.popNotifySearch('persistent_notification', 'n2', 'd_n2: turned on', extraFields={ 'data': { 'a':1,'b':2,'c':3 }})
    assert service_calls.isEmpty()

async def test_actions(hass, service_calls, hass_storage, caplog):
    await setAndWait(hass, "sensor.a", 'off')
    cfg = { 'alert2': { } }
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2, 'alertInfos': [
        { 'uiId': 1, 'cfg': { 'domain': 'd', 'name': 'n1', 'condition':'sensor.a',
                              'actions_on': "{ actions: [ { action: system_log.write, data: { level: info, message: happy }}]}" }}
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage',
                                       'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    assert await async_setup_component(hass, 'system_log', cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    logMsg = r'INFO[^\n]+happy'
    assert not re.search(logMsg, caplog.text, flags=re.DOTALL)
    await setAndWait(hass, "sensor.a", 'on')
    service_calls.popNotifyEmpty('persistent_notification', 'd_n1: turned on')
    assert re.search(logMsg, caplog.text, flags=re.DOTALL)
    
async def test_conflict(hass, service_calls, hass_storage, hass_client):
    # Was bug where conflicting alert definitions made manageAlert:search to die
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'd', 'name': 't1', 'condition': 'off' },
        { 'domain': 'd', 'name': 't3', 'condition': 'off' },
        ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({'nextAlertUiId': 3, 'alertInfos' : [
        {'uiId':1,'cfg': { 'domain': 'd', 'name': 't1', 'condition': 'off' }},
        {'uiId':2,'cfg': { 'domain': 'd', 'name': 't3', 'condition': 'off' }},
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg, noErrors=False)
    service_calls.popNotifySearch('persistent_notification', 't3', 'Duplicate declaration.*name=t3')
    service_calls.popNotifyEmpty('persistent_notification', 'Duplicate declaration.*name=t1')
    assert gad.alerts['d']['t1']
    
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': '' } } )
    assert rez == { 'results': [
        {'uiId': 1, 'id': 'alert2.d_t1', 'domain': 'd', 'name': 't1', 'failedToLoad': True},
        {'uiId': 2, 'id': 'alert2.d_t3', 'domain': 'd', 'name': 't3', 'failedToLoad': True},
    ] }
    assert service_calls.isEmpty()

    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': 'd_t1' } } )
    assert rez == { 'results': [{'uiId':1,'id': 'alert2.d_t1', 'domain': 'd', 'name': 't1', 'failedToLoad': True}] }
    assert service_calls.isEmpty()

    # Working with ok alert should be fine
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'t2', 'condition': "off" } })
    assert rez == { 'uiId': 3 }
    assert service_calls.isEmpty()
    assert gad.alerts['d']['t2']
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId': 3, 'cfg': {'domain':'d', 'name':'t2', 'condition': "no" } }})
    assert rez == { }
    assert service_calls.isEmpty()
    assert gad.alerts['d']['t2']
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': 3 } })
    assert rez == { }
    assert service_calls.isEmpty()
    assert not 't2' in gad.alerts['d']

    # Create dup or update of invalid alert should fail
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'t1', 'condition': "no" } })
    assert re.search('already exists', rez['error'])
    assert service_calls.isEmpty()
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':1, 'cfg': { 'domain':'d', 'name':'t1', 'condition': "no" } }})
    assert re.search('Duplicate declaration', rez['error'])
    assert service_calls.isEmpty()

    # Delete of invalid alert should be fine
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': 1 } })
    assert rez == { }
    assert service_calls.isEmpty()
    # YAML alert continues to exist
    assert gad.alerts['d']['t1']

    # Convert of invalid alert to valid one, should be fine
    rez = await tpost("/api/alert2/manageAlert", {'update': { 'uiId':2, 'cfg': { 'domain':'d', 'name':'t4', 'condition': "no" } }})
    assert rez == { }
    assert service_calls.isEmpty()
    assert set(gad.alerts['d'].keys()) == set(['t1','t3', 't4'])
    

async def test_intl(hass, service_calls, hass_storage, hass_client):
    # Was bug where conflicting alert definitions made manageAlert:search to die
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : [
        { 'domain': 'd', 'name': 't1_ö', 'condition': 'off' },
        { 'domain': 'd', 'name': 't1_a', 'condition': 'off' },
        ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 3, 'alertInfos': [
        {'uiId':1,'cfg':{ 'domain': 'd', 'name': 't1_o', 'condition': 'off' }},
        {'uiId':2,'cfg':{ 'domain': 'd', 'name': 't1_ä', 'condition': 'off' }},
    ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    service_calls.popNotifySearch('persistent_notification', 'd=d/n=t1_o and d=d/n=t1_ö', 'Domain/name alias.*produce entity_id=alert2.d_t1_o')
    service_calls.popNotifySearch('persistent_notification', 'd=d/n=t1_ä and d=d/n=t1_a', 'Domain/name alias.*produce entity_id=alert2.d_t1_a')
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    assert set(gad.alerts['d'].keys()) == set([ 't1_a', 't1_ö'])

async def test_reminder_msg(hass, service_calls, hass_storage, hass_client):
    cfg = { 'alert2' : { 'defaults': {
        'reminder_message': 'foo'
    }, 'alerts' : []}}
    uiCfg = getInitUiCfg()
    uiCfg.update({'nextAlertUiId':2, 'alertInfos' : [
        # null overrides default, restoring to native default
        {'uiId':1,'cfg':{ 'domain': 'd', 'name': 't1', 'condition': 'off', 'reminder_message': 'null' }},
    ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    gad = hass.data[DOMAIN]
    assert gad.alerts['d']['t1']._reminder_message_template == None

async def test_anon_gen(hass, service_calls, hass_storage, hass_client):
    cfg = { 'alert2' : { 'defaults': { }, 'alerts' : []}}
    anonCfg = { 'domain': 'd-{{ "d" }}', 'name': 'n2-{{ genElem }}', 'condition': 'off', 'generator' : '[ "y" ]' }
    uiCfg = getInitUiCfg()
    uiCfg.update({'nextAlertUiId':3, 'alertInfos' : [
        {'uiId':1,'cfg':{ 'domain': 'd-{{ "d" }}', 'name': 'n1-{{ genElem }}', 'condition': 'off',
                          'generator_name': 'g1', 'generator' : '[ "z" ]' }},
        {'uiId':2,'cfg':anonCfg},
    ]})
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)
    assert set(gad.alerts['d-d'].keys()) == set([ 'n2-y', 'n1-z'])

    assert hass.states.get('alert2.d_d_n2_y').attributes['friendly_name'] == 'd-d_n2-y'
    anonCfg['friendly_name'] = 'ff'
    rez = await tpost("/api/alert2/manageAlert", {'update': {'uiId':2, 'cfg':anonCfg }})
    assert rez == {}
    assert hass.states.get('alert2.d_d_n2_y').attributes['friendly_name'] == 'ff'
    assert service_calls.isEmpty()

    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': '' } } )
    assert rez == { 'results': [
        {'uiId': 1, 'id': 'sensor.alert2generator_g1', 'domain': 'alert2generator', 'name': 'g1'},
        {'uiId': 2, 'id': 'sensor.alert2generator_anonymous_1', 'domain': 'alert2generator', 'name': 'anonymous_1'},
    ] }

    rez = await tpost("/api/alert2/manageAlert", {'delete': {'uiId':2 }})
    assert rez == {}
    rez = await tpost("/api/alert2/manageAlert", {'search': { 'str': '' } } )
    assert rez == { 'results': [
        {'uiId': 1, 'id': 'sensor.alert2generator_g1', 'domain': 'alert2generator', 'name': 'g1'},
    ] }
    assert set(gad.alerts['d-d'].keys()) == set([ 'n1-z'])
    
#and test that anon generators list generated ents in UI    

async def test_bad_store(hass, service_calls, hass_storage, hass_client,  monkeypatch):
    cfg = { 'alert2' : { 'defaults': {    }, 'alerts' : []}}
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': 'foobar' }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg, noErrors=False)
    service_calls.popNotifyEmpty('persistent_notification', 'loaded bad storage.*expected a mapping.*from foobar')

    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'t1', 'condition': "no" } })
    assert re.search('Preventing updates', rez['error'])
    assert service_calls.isEmpty()
    rez = await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': 1 } })
    assert re.search('Preventing updates', rez['error'])
    assert service_calls.isEmpty()

async def test_bad_store2(hass, service_calls, hass_storage, hass_client,  monkeypatch):
    cfg = { 'alert2' : { 'defaults': {    }, 'alerts' : []}}
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': None }
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, cfg)

    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'t1', 'condition': "no" } })
    assert rez == { 'uiId': 1 }
    assert service_calls.isEmpty()

async def test_bad_store3(hass, service_calls, hass_storage, hass_client,  monkeypatch):
    cfg = { 'alert2' : { 'defaults': {    }, 'alerts' : []}}
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': { 'x': 3 } }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    service_calls.popNotifyEmpty('persistent_notification', 'loaded bad storage.*not a valid option')

async def test_regex(hass, service_calls, hass_storage):
    # Test regex replace and escaping
    #
    # In dev tools, this works:
    #    {{ "xaax"|regex_replace("x(.*)x","y\\1y") }}
    #
    # Also, in alert created in the UI, you only need two backslashes:
    #
    #   name....   {{genElem|regex_replace('x(.*)x','y\\1z') }}
    #
    # However, in actual yaml, you need 4 "\"
    #
    #   name: "{{ genElem|regex_replace('x(.*)x', 'y\\\\1y') }}"
    #
    cfg = { 'alert2': { 'alerts': [
        { 'domain': 'test', 'name': '{{ genElem|regex_replace("x(.*)x", "y\\\\1y") }}', 'generator': [ 'xAAx', 'xBBx' ],'condition': 'off' },
        ]}}
    uiCfg = getInitUiCfg()
    uiCfg.update({ 'nextAlertUiId': 2,
                   'alertInfos': [
                       {'uiId': 1, 'cfg': { 'domain': 'test2', 'name': '{{ genElem|regex_replace("x(.*)x", "y\\\\1y") }}', 'generator': "[ 'xAAx', 'xBBx' ]",'condition': 'off' }}  ] })
    hass_storage['alert2.storage'] = { 'version': 2, 'minor_version': 1, 'key': 'alert2.storage', 'data': uiCfg }
    assert await async_setup_component(hass, DOMAIN, cfg)
    await hass.async_start()
    await hass.async_block_till_done()
    assert service_calls.isEmpty()

    assert hass.states.get('sensor.alert2generator_anonymous_0').state == '2'
    assert hass.states.get('sensor.alert2generator_anonymous_1').state == '2'
    
    registeredEnts = set(['alert2.alert2_error', 'alert2.alert2_warning', 'alert2.alert2_global_exception',
                      'alert2.test_yaay', 'alert2.test_ybby',
                      'alert2.test2_yaay', 'alert2.test2_ybby',
                      ])
    entities = er.async_get(hass).entities
    _LOGGER.warning(list(entities.keys()))
    assert set(entities.keys()) == registeredEnts

async def test_deleted_alert_refires_when_recreated(hass, service_calls, hass_client):
    # A UI alert deleted while on, then created again with the same name, starts fresh.
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, { 'alert2': {} })
    await setAndWait(hass, 'sensor.a', 'on')
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    firstOn = hass.states.get('alert2.d_n1').attributes['last_on_time']

    assert await tpost("/api/alert2/manageAlert", {'delete': { 'uiId': rez['uiId'] } }) == {}
    assert service_calls.isEmpty()

    await asyncio.sleep(0.1)
    await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    assert hass.states.get('alert2.d_n1').attributes['last_on_time'] > firstOn

async def test_edited_alert_keeps_history(hass, service_calls, hass_client):
    # Editing a UI alert is not a delete: it keeps its history and does not notify again.
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, { 'alert2': {} })
    await setAndWait(hass, 'sensor.a', 'on')
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    firstOn = hass.states.get('alert2.d_n1').attributes['last_on_time']

    assert await tpost("/api/alert2/manageAlert", {'update': { 'uiId': rez['uiId'], 'cfg': { 'domain':'d', 'name':'n1', 'condition':'sensor.a', 'delay_on_secs': '1' } } }) == {}
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    assert hass.states.get('alert2.d_n1').attributes['last_on_time'] == firstOn

async def test_edited_generator_keeps_history(hass, service_calls, hass_client):
    # Editing a UI generator (here its generator template) does not make its generated alerts start fresh either.
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, { 'alert2': {} })
    await setAndWait(hass, 'sensor.a', 'on')
    gcfg = { 'domain':'d', 'name':'{{ genElem }}', 'generator_name':'g1', 'generator':'x1', 'condition':'sensor.a' }
    rez = await tpost("/api/alert2/manageAlert", {'create': gcfg })
    service_calls.popNotifyEmpty('persistent_notification', 'd_x1: turned on')
    firstOn = hass.states.get('alert2.d_x1').attributes['last_on_time']

    assert await tpost("/api/alert2/manageAlert", {'update': { 'uiId': rez['uiId'], 'cfg': { **gcfg, 'generator': '{{ ["x1"] }}' } } }) == {}
    await hass.async_block_till_done()
    assert service_calls.isEmpty()
    assert hass.states.get('alert2.d_x1').attributes['last_on_time'] == firstOn

async def test_renamed_alert_name_starts_fresh(hass, service_calls, hass_client):
    # An edit that renames an alert deletes the old name, so a new alert with the old name starts fresh.
    (tpost, client, gad) = await startAndTpost(hass, service_calls, hass_client, { 'alert2': {} })
    await setAndWait(hass, 'sensor.a', 'on')
    rez = await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    firstOn = hass.states.get('alert2.d_n1').attributes['last_on_time']

    assert await tpost("/api/alert2/manageAlert", {'update': { 'uiId': rez['uiId'], 'cfg': { 'domain':'d', 'name':'n2', 'condition':'sensor.a' } } }) == {}
    service_calls.popNotifyEmpty('persistent_notification', 'd.n2: turned on')
    assert hass.states.get('alert2.d_n1') is None

    await asyncio.sleep(0.1)
    await tpost("/api/alert2/manageAlert", {'create': { 'domain':'d', 'name':'n1', 'condition':'sensor.a' } })
    service_calls.popNotifyEmpty('persistent_notification', 'd.n1: turned on')
    assert hass.states.get('alert2.d_n1').attributes['last_on_time'] > firstOn
