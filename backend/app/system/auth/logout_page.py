"""Logout recovery uses the portal's canonical brand assets, without auto login."""
from html import escape
from urllib.parse import urlsplit
from app.system.config import portal_login_url


def logout_page(settings):
    try:
        target = portal_login_url(settings)
        origin = urlsplit(target)
        assets = escape(origin.scheme+'://'+origin.netloc+'/assets/auth', quote=True)
        link = '<a class="portal-primary" href="'+escape(target, quote=True)+'">前往门户统一登录</a>'
    except ValueError:
        assets, link = '', ''
    return (f'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>统一退出未完成 · 统一系统门户</title>'
        f'<link rel="stylesheet" href="{assets}/css/portal-login.css"></head>'
        '<body><main class="portal-login-layout"><header class="portal-brand">'
        f'<img src="{assets}/img/brand.svg" alt="" width="40" height="40">'
        '<div><strong>迅芯通创</strong><span>统一系统门户</span></div></header>'
        '<aside class="portal-intro"><h2>一个入口，<br>连接所有系统</h2><p>让工作更高效</p></aside>'
        '<section class="portal-form" aria-labelledby="page-title">'
        '<h1 id="page-title">统一退出未完成</h1>'
        '<p class="portal-alert" role="alert">无法确认统一退出结果。如已从本系统退出，本地会话已撤销；'
        '统一会话可能仍然有效，请重试统一退出或联系管理员。</p>'
        '<form method="post" action="/api/auth/oidc/logout/retry">'
        '<button type="submit">重试统一退出</button></form>'
        f'<p>{link}</p><p class="portal-help">重新登录后将进入门户首页。</p></section>'
        '</main><footer class="portal-copyright">© 2026 迅芯通创 | 内部系统门户</footer></body></html>')
