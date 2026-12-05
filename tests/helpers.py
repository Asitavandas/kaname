from kaname.policy import VerifiedIdentity


# Reviewed current-source ASTs for the Meraki routes in PR #203. The historical
# installer manifests remain pinned to the releases they originally governed.
MERAKI_SERVER_PINS = {
    'DevelopmentServer.__init__': 'b0a1517f34a759e0820bf2430781ec7dcdf3daa19bec16ba8726af5e261dc4c0',
    'Handler.get_response': 'aeb13dc892211bea1d9ffa045b0d309f2b73700bce483115aec6ef7007fa9586',
    'Handler.do_POST': 'ec7c79d8962b2d63781d82ee59fe2b47609e2d0db57c64797af0adf686302b9a',
    'Handler.meraki_post': '227fb6e65d8a5282867a3444e47cf078bb46cddd7dd3cb828b9b1ddae6e16713',
}


def policy(**changes):
    value = {'id': 'corporate', 'name': 'Corporate', 'enabled': True,
             'conditions': {'group_sids': ['S-1-5-21-10-20-30-40'], 'access_types': ['wired', 'wireless'], 'nas_ips': []},
             'constraints': {'eap_methods': ['EAP-TLS'], 'require_domain_device': True},
             'action': 'allow', 'vlan': 120}
    value.update(changes)
    return value


def identity(**changes):
    value = dict(authenticated=True, directory_available=True, account_enabled=True,
                 domain_device=True, group_sids=frozenset({'S-1-5-21-10-20-30-40'}),
                 access_type='wired', nas_ip='192.0.2.2', eap_method='EAP-TLS')
    value.update(changes)
    return VerifiedIdentity(**value)


def config():
    return {'appliance_fqdn': 'kaname.lab.example', 'ad_domain': 'lab.example',
            'dc_ips': ['192.0.2.10'], 'radius_clients': [{'name': 'SW1', 'ip': '192.0.2.2', 'access_type': 'wired'}],
            'access_modes': ['wired', 'wireless']}
