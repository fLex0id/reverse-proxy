import json, sys
try:
    with open(sys.argv[1], encoding='utf-8') as f: x=json.load(f)
    out={a['tag']: a for a in x['outbounds']}
    assert x['outbounds'][0]['tag']=='block' and out['block']['protocol']=='blackhole'
    route=x['routing']
    bal={a['tag']: a for a in route.get('balancers', [])}
    for b in bal.values():
        assert b.get('fallbackTag')=='block'
    if 'exit' in bal:
        assert route['rules'][0] == {'type': 'field', 'inboundTag': ['socks-in'], 'balancerTag': 'exit'}
        reverse = {client.get('reverse', {}).get('tag') for inbound in x['inbounds']
                   if inbound['protocol'] == 'vless' for client in inbound['settings']['clients']}
        allowed = {'to-exit'} | ((reverse & {'r-xhttp', 'r-xhttp2'}) - out.keys())
        selectors = set(bal['exit']['selector'])
        assert selectors and selectors <= allowed
    else:
        assert route['rules'][0] == {'type': 'field', 'inboundTag': ['socks-in'], 'outboundTag': 'to-exit'}
    if 'exit' not in bal or 'to-exit' in bal['exit']['selector']:
        assert any(a.get('tag')=='to-exit' and a.get('protocol')=='freedom' and
                   a.get('streamSettings',{}).get('sockopt',{}).get('mark')==255
                   for a in x['outbounds'])
except (OSError, ValueError, KeyError, IndexError, AssertionError, TypeError):
    sys.exit(1)
