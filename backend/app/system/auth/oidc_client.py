"""OIDC protocol adapter. Tokens never leave the server."""
from functools import lru_cache
from urllib.parse import urlsplit
from authlib.integrations.starlette_client import OAuth
from joserfc import jwt
from joserfc.jwk import KeySet
from joserfc.jws import JWSRegistry


def configured(settings):
    issuer = urlsplit(settings.oidc_issuer_uri)
    public = urlsplit(settings.app_public_url)
    if (issuer.scheme != 'https' or not issuer.hostname or issuer.query or issuer.fragment or issuer.username
        or public.scheme != 'https' or not public.hostname or public.query or public.fragment
        or public.username or public.path not in ('', '/')
        or not settings.oidc_client_id or not settings.oidc_client_secret):
        raise ValueError('Unified login is not configured')
    return settings.app_public_url.rstrip('/')


@lru_cache(maxsize=4)
def remote(issuer, client_id, client_secret, verify=True):
    oauth = OAuth()
    oauth.register('keycloak', client_id=client_id, client_secret=client_secret,
        server_metadata_url=issuer.rstrip('/')+'/.well-known/openid-configuration',
        client_kwargs={'scope':'openid profile', 'code_challenge_method':'S256', 'timeout':15, 'verify':verify})
    return oauth.create_client('keycloak')


async def provider(settings):
    configured(settings)
    verify = str(settings.config_path(settings.ssl_cert_file)) if settings.ssl_cert_file else True
    client = remote(settings.oidc_issuer_uri, settings.oidc_client_id, settings.oidc_client_secret, verify)
    metadata = await client.load_server_metadata()
    if metadata.get('issuer') != settings.oidc_issuer_uri:
        raise ValueError('Issuer mismatch')
    for name in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'end_session_endpoint'):
        endpoint = urlsplit(metadata.get(name, ''))
        if endpoint.scheme != 'https' or not endpoint.hostname or endpoint.username or endpoint.fragment:
            raise ValueError('Unsafe OIDC metadata')
    # Keycloak signs ID/logout tokens with RS256; do not accept symmetric/none.
    metadata['id_token_signing_alg_values_supported'] = ['RS256']
    return client, metadata


async def logout_claims(client, settings, encoded):
    keys = KeySet.import_key_set(await client.fetch_jwk_set())
    from joserfc.errors import InvalidKeyIdError
    try:
        token = jwt.decode(encoded, keys, registry=JWSRegistry(algorithms=['RS256']))
    except InvalidKeyIdError:
        keys = KeySet.import_key_set(await client.fetch_jwk_set(force=True))
        token = jwt.decode(encoded, keys, registry=JWSRegistry(algorithms=['RS256']))
    claims = token.claims
    import time
    now = time.time()
    aud = claims.get('aud')
    if isinstance(aud, str):
        aud = [aud]
    if (claims.get('iss') != settings.oidc_issuer_uri or settings.oidc_client_id not in (aud or [])
        or not isinstance(claims.get('iat'), (int,float)) or not now-300 <= claims['iat'] <= now+30
        or ('exp' in claims and claims['exp'] <= now) or not isinstance(claims.get('jti'), str)
        or not claims['jti'] or len(claims['jti']) > 512 or 'nonce' in claims
        or not isinstance(claims.get('events'), dict)
        or claims['events'].get('http://schemas.openid.net/event/backchannel-logout') != {}
        or not (claims.get('sid') or claims.get('sub'))):
        raise ValueError('Invalid logout token')
    for name in ('sid','sub'):
        if name in claims and (not isinstance(claims[name], str) or not 0 < len(claims[name]) <= 255):
            raise ValueError('Invalid logout identity')
    return claims
