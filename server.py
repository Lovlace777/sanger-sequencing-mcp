"""stdio MCP entry point; never log credentials or vendor payloads."""
from __future__ import annotations

import threading
from functools import wraps
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from seqmcp.client import Provider, SequencingError, Vendor, local_files, read_result, status, sync

mcp = FastMCP("sequencing-results", log_level="WARNING",
              instructions="查询和下载当前用户的华大、擎科 Sanger 测序结果。工具不支持下单、付款、取消、返样。结果状态与拼接状态需分别解释。")
lock = threading.RLock()
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
DOWNLOAD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)


def guarded(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        with lock:
            try:
                return {"ok": True, "data": fn(*args, **kwargs)}
            except SequencingError as exc:
                return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
            except Exception as exc:
                return {"ok": False, "error": {"code": "internal_error", "message": f"本机错误 ({type(exc).__name__})；未输出敏感请求信息"}}
    return wrapped


@mcp.tool(annotations=READ)
@guarded
def sequencing_status(provider: Provider) -> dict:
    """实时验证加密会话，返回订单数量及最新订单。会话失效时需通过已登录 Chrome 刷新。"""
    return status(provider)


@mcp.tool(annotations=READ)
@guarded
def sequencing_list_orders(provider: Provider, since: str = "", until: str = "", order_number: str = "") -> dict:
    """完整分页查询当前账户订单。日期 YYYY-MM-DD，可按订单编号精确过滤。"""
    with Vendor(provider) as api:
        orders = api.orders(since, until, order_number)
    return {"count": len(orders), "orders": orders}


@mcp.tool(annotations=READ)
@guarded
def sequencing_list_samples(provider: Provider, order: str = "", sample_name: str = "") -> dict:
    """查询样本、引物、成功/失败、拼接状态和质检信息。擎科需填写订单号或内部 ID。"""
    with Vendor(provider) as api:
        selected = api.resolve_order(order) if order else None
        samples = api.samples(selected, sample_name)
    return {"count": len(samples), "samples": samples}


@mcp.tool(annotations=DOWNLOAD)
@guarded
def sequencing_download_order(provider: Provider, order: str,
                              kind: Literal["results", "assembly", "combined"] = "results",
                              force: bool = False) -> dict:
    """下载原始 ZIP 到本机并校验 CRC/SHA256；不重复下载未变化的结果。华大支持 combined；
    擎科分别调用 results、assembly。下载可能更新网站的已下载标记，不修改实验订单。"""
    with Vendor(provider) as api:
        return api.download(order, kind, force)


@mcp.tool(annotations=DOWNLOAD)
@guarded
def sequencing_sync(provider: Provider, since: str = "", until: str = "", download: bool = True) -> dict:
    """同步指定日期范围的订单、样本及结果，默认最近30天。华大含拼接，擎科默认原始结果；
    所有失败单独记录，complete=false 表示本次并非全部成功。"""
    return sync(provider, since, until, download)


@mcp.tool(annotations=READ)
@guarded
def sequencing_local_files(provider: str = "", order_number: str = "") -> dict:
    """列出本地已保存的 ZIP、内部文件清单、SHA256 和下载时间，不访问外网。"""
    return {"orders": local_files(provider, order_number)}


@mcp.tool(annotations=READ)
@guarded
def sequencing_read_result(archive_path: str, member: str) -> dict:
    """读取已下载 ZIP 内的 AB1/FASTA/SEQ。AB1 返回序列和 Q20/Q30 碱基数量；
    不把原始质量计数等同于构建成功或突变验证。文件名来自 sequencing_local_files。"""
    return read_result(archive_path, member)


if __name__ == "__main__":
    mcp.run(transport="stdio")
