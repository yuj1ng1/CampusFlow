"""按逐跳 DNS 与连接地址校验抓取公开网页，供知识库与网页工具复用。"""

import asyncio
import ipaddress
import socket
from dataclasses import dataclass

import httpx
from bs4 import BeautifulSoup

from backend.app.core.errors import BusinessError
from backend.app.core.network import is_transient_status, retry_transient

WEB_TIMEOUT = 8.0
WEB_MAX_TEXT_CHARS = 4000
_MAX_RESPONSE_BYTES = 512 * 1024
_MAX_REDIRECTS = 4
_HTML_TYPES = {"text/html", "application/xhtml+xml"}
_NAT64_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


@dataclass(frozen=True, slots=True)
class PublicNotice:
    """提供公开网页的原始来源、标题与已截断正文。"""

    source_url: str
    title: str
    text: str


def validate_web_url(value: str) -> httpx.URL:
    """仅接受无认证信息的 HTTP(S) URL，并移除不参与请求的片段。"""
    try:
        url = httpx.URL(value.strip())
        # URL 路由不接受 file、非 HTTP 协议、带凭据的地址或 IPv6 作用域。
        if (
            url.scheme not in {"http", "https"}
            or not url.host
            or url.userinfo
            or "%" in url.host
            or url.port == 0
            or (url.port is not None and url.port > 65535)
        ):
            raise ValueError
        return url.copy_with(fragment=None)
    except (httpx.InvalidURL, ValueError):
        raise BusinessError(422, "WEB_URL_FORBIDDEN", "网址必须是无认证信息的公开 HTTP(S) 地址") from None


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return not (
            address.scope_id is not None
            or address.ipv4_mapped
            or address.is_site_local
            or address.sixtofour
            or address.teredo
            or any(address in network for network in _NAT64_NETWORKS)
        )
    return True


async def _resolve_public_ip(url: httpx.URL) -> str:
    host = url.raw_host.decode("ascii")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        port = url.port or (443 if url.scheme == "https" else 80)
        resolved = await asyncio.get_running_loop().getaddrinfo(
            host,
            port,
            type=socket.SOCK_STREAM,
            proto=socket.IPPROTO_TCP,
        )
        addresses = {ipaddress.ip_address(item[4][0]) for item in resolved}
    else:
        addresses = {literal}

    # DNS 只要返回一个内网或保留地址就拒绝整跳，连接时固定为已核验 IP。
    if not addresses or not all(map(_is_public, addresses)):
        raise BusinessError(422, "WEB_URL_FORBIDDEN", "网页指向内网或保留地址，已拒绝抓取")
    return str(min(addresses, key=lambda address: (address.version, int(address))))


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return is_transient_status(exc.response.status_code)
    if isinstance(exc, socket.gaierror):
        return exc.errno == socket.EAI_AGAIN
    return isinstance(exc, (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError))


def _notice_text(data: bytes, media_type: str, encoding: str | None) -> tuple[str, str]:
    if media_type not in _HTML_TYPES:
        return "", data.decode(encoding or "utf-8", errors="replace").strip()

    soup = BeautifulSoup(data, "html.parser", from_encoding=encoding)
    for element in soup.select("script,style,noscript,template,nav,footer,aside"):
        element.decompose()
    main = soup.find("article") or soup.find("main") or soup.body or soup
    heading = main.find("h1") or soup.title
    title = heading.get_text(" ", strip=True) if heading is not None else ""
    return title, main.get_text("\n", strip=True)


async def _download(client: httpx.AsyncClient, first_url: httpx.URL) -> PublicNotice:
    url = first_url
    for hop in range(_MAX_REDIRECTS + 1):
        ip = await _resolve_public_ip(url)
        request = httpx.Request(
            "GET",
            url.copy_with(host=ip),
            headers={
                "Host": url.netloc.decode("ascii"),
                "Accept": "text/html, application/xhtml+xml, text/plain",
                "Accept-Encoding": "identity",
            },
            # 用原域名核验 TLS 证书，实际 TCP 连接只使用上面固定的 IP。
            extensions={"sni_hostname": url.raw_host.decode("ascii")},
        )
        response = await client.send(request, stream=True, follow_redirects=False)
        try:
            if response.status_code in {301, 302, 303, 307, 308}:
                target = response.headers.get("Location")
                if not target or hop == _MAX_REDIRECTS:
                    raise BusinessError(502, "WEB_REDIRECT_LIMIT", "网页跳转缺少目标或超过次数上限")
                url = validate_web_url(str(url.join(target)))
                continue

            response.raise_for_status()
            media_type = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if media_type not in _HTML_TYPES | {"text/plain"}:
                raise BusinessError(422, "WEB_CONTENT_UNSUPPORTED", "网页需返回 HTML 或纯文本正文")
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise BusinessError(422, "WEB_CONTENT_UNSUPPORTED", "网页需支持直接读取未压缩正文")

            body = bytearray()
            async for part in response.aiter_bytes(chunk_size=16 * 1024):
                body.extend(part[:_MAX_RESPONSE_BYTES - len(body)])
                if len(body) == _MAX_RESPONSE_BYTES:
                    break
            title, content = await asyncio.to_thread(
                _notice_text,
                bytes(body),
                media_type,
                response.charset_encoding,
            )
            if not content:
                raise BusinessError(422, "WEB_CONTENT_EMPTY", "网页没有可导入的正文")
            return PublicNotice(str(first_url), (title or url.host)[:255], content[:WEB_MAX_TEXT_CHARS])
        finally:
            await response.aclose()
    raise BusinessError(502, "WEB_REDIRECT_LIMIT", "网页跳转超过次数上限")


async def fetch_public_notice(value: str) -> PublicNotice:
    """在 8 秒内完成校验、下载和正文提取，每次跳转均校验目标。"""
    url = validate_web_url(value)
    if len(str(url)) > 512:
        raise BusinessError(422, "WEB_URL_TOO_LONG", "来源网址超过 512 字符")
    try:
        async with asyncio.timeout(WEB_TIMEOUT), httpx.AsyncClient(
            trust_env=False,
            timeout=WEB_TIMEOUT,
            limits=httpx.Limits(max_keepalive_connections=0),
        ) as client:
            return await retry_transient(lambda: _download(client, url), _is_transient)
    except (httpx.TimeoutException, TimeoutError):
        raise BusinessError(504, "WEB_FETCH_TIMEOUT", "抓取公开网页超时") from None
    except (httpx.HTTPError, httpx.InvalidURL, OSError, LookupError, ValueError):
        raise BusinessError(502, "WEB_FETCH_FAILED", "无法抓取公开网页") from None
