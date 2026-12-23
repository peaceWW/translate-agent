"""Launch one environment and expose its local readiness URL to manage scripts."""
import argparse
import os
import socket
from pathlib import Path

import uvicorn
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from app.system.config import get_settings, portal_login_url
from app.system.yaml_config import PROFILES


def check_deployment(settings):
    from app.system.auth.oidc_client import configured
    from app.system.auth.provider import AUTH_PROVIDERS
    from app.system.model.config import load_model_config
    from app.system.model.provider import MODEL_PROVIDERS
    from app.system.storage.provider import STORAGE_PROVIDERS

    AUTH_PROVIDERS.require(settings.auth_mode)
    MODEL_PROVIDERS.require(settings.model_provider)
    STORAGE_PROVIDERS.require(settings.storage_backend)
    # Loopback + reverse proxy is the default topology. A single-machine install
    # that should be reachable from any address opts out with an explicit flag.
    if settings.host != "127.0.0.1" and not settings.allow_remote_bind:
        raise ValueError(
            "部署环境须在 127.0.0.1 上监听，由反向代理对外提供服务；"
            "如需直接对外监听，请在 server 段设置 allow_remote_bind: true")
    if settings.auth_mode != "sso":
        raise ValueError("UAT/PRD 必须使用统一身份认证")
    configured(settings)
    portal_login_url(settings)
    if settings.ssl_cert_file and not settings.config_path(settings.ssl_cert_file).is_file():
        raise ValueError("找不到 oidc.ssl_cert_file 指定的 CA 文件")
    if not settings.database_url:
        raise ValueError("请填写当前环境的 database.url")
    try:
        make_url(settings.database_url)
    except ArgumentError:
        raise ValueError("database.url 格式错误") from None
    if settings.storage_backend == "s3" and not all((settings.s3_endpoint_url, settings.s3_access_key,
                                                       settings.s3_secret_key, settings.s3_bucket)):
        raise ValueError("S3 存储配置不完整")
    load_model_config()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=PROFILES)
    parser.add_argument("action", choices=("start", "check", "port"))
    parser.add_argument("--expect-dist", type=Path)
    parser.add_argument("--bind", action="store_true", help="Check that the configured port can be bound")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    os.environ["APP_PROFILE"] = args.profile

    settings = get_settings()
    if args.action == "port":
        print(settings.port)
        return

    deployed = args.profile != "local"
    if deployed:
        if args.reload:
            parser.error("--reload 仅用于 local")
        check_deployment(settings)
    if args.expect_dist and settings.config_path(settings.frontend_dist or "../frontend/dist") != args.expect_dist.resolve():
        parser.error("server.frontend_dist 必须指向本次部署的 frontend/dist")
    if args.bind:
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((settings.host, settings.port))
    if args.action == "check":
        return
    # A local profile with a built SPA behaves like a single-machine install:
    # one process serves both the API and the page. Without dist it stays API-only
    # so the Vite dev server can proxy to it.
    serves_spa = deployed or settings.config_path(settings.frontend_dist or "../frontend/dist").is_dir()
    uvicorn.run("app.web:app" if serves_spa else "app.main:app", host=settings.host,
                port=settings.port, reload=args.reload, access_log=not deployed, workers=1)


if __name__ == "__main__":
    main()
