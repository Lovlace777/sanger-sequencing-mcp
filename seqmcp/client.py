"""Vendor-specific, authenticated read/export operations only."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Literal

import httpx

from .vault import STATE, load

Provider = Literal["bgi", "tsingke"]
ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("SEQUENCING_DATA_DIR", str(ROOT / "data"))).resolve()
CST = timezone(timedelta(hours=8))


class SequencingError(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


def now():
    return datetime.now(CST).isoformat(timespec="seconds")


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate_date(value):
    if value:
        try:
            date.fromisoformat(value)
        except ValueError:
            raise SequencingError("invalid_date", "日期必须为 YYYY-MM-DD") from None
    return value


def validate_zip(content: bytes):
    """Validate before storing. Do not extract vendor filenames."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            items = [i for i in archive.infolist() if not i.is_dir()]
            if not items:
                raise SequencingError("empty_archive", "服务器返回了空压缩包")
            if len(items) > 10000 or sum(i.file_size for i in items) > 1024**3:
                raise SequencingError("archive_too_large", "压缩包超出安全检查上限")
            for item in items:
                path = PurePosixPath(item.filename.replace("\\", "/"))
                if path.is_absolute() or ".." in path.parts or ":" in item.filename:
                    raise SequencingError("unsafe_archive", "压缩包包含不安全的文件路径")
                if item.compress_size and item.file_size / item.compress_size > 1000:
                    raise SequencingError("archive_too_large", "压缩比超出安全检查上限")
            if archive.testzip():
                raise SequencingError("corrupt_archive", "压缩包 CRC 校验失败")
            return [{"name": i.filename, "bytes": i.file_size, "crc32": f"{i.CRC:08x}"} for i in items]
    except zipfile.BadZipFile:
        raise SequencingError("invalid_download", "下载内容不是有效 ZIP，可能是登录页或服务端错误") from None


class Vendor:
    def __init__(self, provider: Provider):
        if provider not in ("bgi", "tsingke"):
            raise SequencingError("invalid_provider", "provider 必须是 bgi 或 tsingke")
        self.provider = provider
        self.session = load(provider)
        if not self.session:
            raise SequencingError("not_logged_in", f"{provider} 尚无本机加密会话，请先连接已登录的 Chrome 页面")
        cfg = STATE / "config.json"
        config = json.loads(cfg.read_text()) if cfg.exists() else {}
        proxy = os.environ.get("SEQUENCING_PROXY", config.get("proxy")) or None
        self.base = ("https://customer.genomics.cn/customer-self" if provider == "bgi"
                     else "https://www.tsingke.com.cn")
        self.http = httpx.Client(proxy=proxy, timeout=httpx.Timeout(90, connect=12),
                                 follow_redirects=False, trust_env=False,
                                 headers={"User-Agent": "Mozilla/5.0",
                                          "Referer": self.base + "/",
                                          "X-Requested-With": "XMLHttpRequest"})
        if provider == "bgi":
            for c in self.session.get("cookies", []):
                if c["domain"].lstrip(".") != "customer.genomics.cn":
                    raise SequencingError("invalid_session", "华大会话域名不匹配")
                self.http.cookies.set(c["name"], c["value"], domain=c["domain"], path=c["path"])
        else:
            token = self.session.get("authorization")
            if not token:
                raise SequencingError("not_logged_in", "擎科有效会话缺失")
            self.http.headers.update({"Authorization": token, "channel": "customer-ui"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method, path, *, binary=False, **kwargs):
        if not path.startswith("/") or path.startswith("//"):
            raise SequencingError("invalid_path", "只允许固定服务地址")
        for attempt in range(3):
            try:
                response = self.http.request(method, self.base + path, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                raise SequencingError("network_error", "无法连接测序服务。请检查网络或 SEQUENCING_PROXY；系统代理未被修改") from None
            except httpx.HTTPError:
                raise SequencingError("network_error", "测序服务网络请求失败，请稍后重试") from None
            if response.status_code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(min(4, 1 + 2 * attempt))
                continue
            break
        if response.status_code in (301, 302, 303, 307, 308, 401, 403):
            raise SequencingError("not_logged_in", f"{self.provider} 会话已失效或访问被拒绝，请在 Chrome 登录后刷新本机会话")
        if binary and response.status_code == 200 and not response.headers.get("content-type", "").startswith(("text/html", "application/json")):
            if len(response.content) > 256 * 1024**2:
                raise SequencingError("download_too_large", "单次下载超过 256 MiB，请缩小范围")
            return response.content
        try:
            value = response.json()
        except ValueError:
            if "登录" in response.text or "login" in response.text.lower():
                raise SequencingError("not_logged_in", f"{self.provider} 返回登录页面，请刷新会话") from None
            raise SequencingError("invalid_response", "测序服务返回了非 JSON 数据") from None
        if response.status_code >= 400 or (self.provider == "bgi" and value.get("code") != 200):
            message = str(value.get("detail") or value.get("msg") or value.get("title") or "服务端拒绝请求")[:240]
            if value.get("code") in (401, 403, 900401):
                raise SequencingError("not_logged_in", "会话已失效，请重新登录")
            raise SequencingError("vendor_error", message)
        if binary:
            raise SequencingError("no_files", "服务端未返回结果文件")
        return value

    def pages(self, path, filters=None):
        """Enumerate every page, rejecting truncated or inconsistent results."""
        rows = []
        first_page = 1 if self.provider == "bgi" else 0
        total = None
        for page in range(first_page, first_page + 500):
            params = dict(filters or {})
            params.update({"page": page})
            if self.provider == "bgi":
                params["rows"] = 100
                data = self.request("POST", path, data=params).get("data", {})
                batch, count = data.get("rows"), data.get("rowCount")
            else:
                params["size"] = 100
                data = self.request("GET", path, params=params)
                batch, count = data.get("list"), data.get("totalCount")
            if not isinstance(batch, list) or not isinstance(count, int):
                raise SequencingError("schema_changed", "分页数据结构发生变化，需要更新适配器")
            if total is not None and count != total:
                raise SequencingError("data_changed", "查询过程中总条数变化，请重新同步")
            total = count
            rows.extend(batch)
            if len(rows) == total:
                return rows
            if not batch or len(rows) > total:
                raise SequencingError("incomplete_results", "服务端分页数量不一致，未把部分结果当作完整结果")
            time.sleep(0.15)
        raise SequencingError("page_limit", "结果超出 500 页，请缩小日期范围")

    def orders(self, since="", until="", order_number=""):
        validate_date(since)
        validate_date(until)
        if self.provider == "bgi":
            rows = self.pages("/lims/order/sequence/orderList")
            out = [{"provider": "bgi", "order_id": r["id"], "order_number": r["orderNumber"],
                    "order_date": r.get("orderDate"), "sample_received_date": (
                        datetime.fromtimestamp(r["sampleDate"] / 1000, CST).date().isoformat()
                        if r.get("sampleDate") else None),
                    "billing_status": {"0": "未结", "1": "已结"}.get(r.get("status"), r.get("status")),
                    "has_assembly": bool(r.get("ctimes"))} for r in rows]
        else:
            rows = self.pages("/restapi/user-web/sequencing-orders", {
                "customerId": self.session["customer_id"], "isSangerOrderType": 1, "sort": "id,desc"})
            out = []
            for row in rows:
                r = row["value"]
                out.append({"provider": "tsingke", "order_id": str(r["id"]), "order_number": r["no"],
                            "order_date": r.get("createTime", "")[:10],
                            "created_at": r.get("createTime"), "completed_at": r.get("endTime"),
                            "status": {"OK": "已完成", "ING": "进行中"}.get(row.get("userWebOrderStatus"), row.get("userWebOrderStatus")),
                            "reaction_count": row.get("totalNum"), "success_count": row.get("okNum"),
                            "download_status": r.get("resultDownloadStatus"), "is_additional_test": r.get("addTestFlag", False)})
        # Client-side filtering avoids silently ignored server query fields.
        return [r for r in out if (not since or (r.get("order_date") or "") >= since)
                and (not until or (r.get("order_date") or "") <= until)
                and (not order_number or order_number == r["order_number"])]

    def resolve_order(self, order_id_or_number):
        matches = [r for r in self.orders() if str(order_id_or_number) in (r["order_id"], r["order_number"])]
        if len(matches) != 1:
            raise SequencingError("order_not_found", "当前账户中没有找到唯一匹配的订单")
        return matches[0]

    def samples(self, order=None, sample_name=""):
        if self.provider == "bgi":
            rows = self.pages("/lims/order/sequence/orderSampleList",
                              {"orderNumber": order["order_number"]} if order else {})
            # The vendor implements a substring filter: H123 also returns
            # H123-1 supplemental orders. Keep the exact order locally.
            if order:
                rows = [r for r in rows if r.get("orderNumber") == order["order_number"]]
            out = []
            for r in rows:
                out.append({"provider": "bgi", "order_number": r.get("orderNumber"),
                            "sample_id": r.get("sampleId"), "reaction_id": r.get("experimentId"),
                            "sample_name": r.get("sampleName"), "sample_serial": r.get("sampleSerialNumber"),
                            "sample_type": r.get("sampleType"), "primer": r.get("primer"),
                            "sample_qc": r.get("sampleStatus"), "result": r.get("result"),
                            "assembly_status": r.get("spliceFlagValue"), "has_assembly": bool(r.get("splicePath")),
                            "assembly_remark": r.get("spliceRemark"), "completed_at": r.get("endTime"),
                            "expected_length": r.get("sampleSeqLength"),
                            "sample_abnormality": r.get("sanomalyTypes"),
                            "sample_abnormality_note": r.get("sanomalyTemarks"),
                            "primer_abnormality": r.get("panomalyTypes"),
                            "primer_abnormality_note": r.get("panomalyTemarks")})
        else:
            if not order:
                raise SequencingError("order_required", "擎科样本查询需要指定订单")
            rows = self.pages(f"/restapi/user-web/sequencing-orders/{order['order_id']}/reaction",
                              {"sort": ["demo.id,asc", "id,asc"]})
            out = []
            for row in rows:
                r = row["value"]
                d = r.get("demo") or {}
                out.append({"provider": "tsingke", "order_number": order["order_number"],
                            "reaction_id": str(r["id"]), "reaction_number": r.get("no"),
                            "sample_id": str(d.get("id", "")), "sample_name": d.get("name"),
                            "primer": (r.get("primer") or {}).get("name"),
                            "result": {"S": "成功", "F": "失败", "ING": "实验中", "PAUSE": "暂停",
                                       "CLOSE": "关闭"}.get(r.get("status"), r.get("status")),
                            "result_code": r.get("reactionlResult"),
                            "assembly_status_code": d.get("result"),
                            "assembly_status": {"WAIT_TEST": "未测通", "OK_TEST": "已测通", "WALKING": "walking",
                                                "EMPTY_CARRIER": "空载体，终止实验", "SIZE_DISCREPANCY": "已通大小不符",
                                                "FAIL_TEST": "测不通", "CANCEL": "取消测通",
                                                "EMPTY": ""}.get(d.get("result"), d.get("result")),
                            "sample_qc_code": d.get("appraisalStatus"),
                            "sample_qc": {"ZC": "正常", "ZCM": "浓度低，最大量测序"}.get(
                                d.get("appraisalStatus"), d.get("appraisalStatus")),
                            "completed_at": r.get("reactionlResultSendTime"),
                            "expected_length": d.get("expectedLength"),
                            "charge_type": row.get("jifeiType")})
        if order and any(x["order_number"] != order["order_number"] for x in out):
            raise SequencingError("scope_mismatch", "查询返回了其他订单，已停止下载")
        return [r for r in out if not sample_name or sample_name.casefold() in (r.get("sample_name") or "").casefold()]

    def download(self, order_id_or_number, kind="results", force=False):
        if kind not in {"results", "assembly", "combined"}:
            raise SequencingError("invalid_kind", "kind 必须是 results、assembly 或 combined")
        order = self.resolve_order(order_id_or_number)
        number = order["order_number"]
        if not re.fullmatch(r"[A-Za-z0-9_-]+", number):
            raise SequencingError("invalid_order", "订单编号不能用于本地文件路径")
        samples = self.samples(order)
        signature = digest(samples)
        folder = DATA / self.provider / number
        index_path = folder / "manifest.json"
        manifest = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {
            "provider": self.provider, "order": order, "archives": []}
        # Record status changes even if no new file is available yet.
        manifest.update(order=order, samples=samples, checked_at=now())
        write_json(index_path, manifest)
        previous = next((a for a in reversed(manifest["archives"])
                         if a["kind"] == kind and a["sample_signature"] == signature), None)
        if previous and not force:
            local = folder / previous["filename"]
            if local.exists() and hashlib.sha256(local.read_bytes()).hexdigest() == previous["sha256"]:
                return {"status": "unchanged", "order_number": number, "path": str(local), **previous}
        if not samples:
            raise SequencingError("no_files", "订单暂无样本记录")
        if self.provider == "bgi":
            experiments = list(dict.fromkeys(s["reaction_id"] for s in samples if s["reaction_id"]))
            sample_ids = list(dict.fromkeys(s["sample_id"] for s in samples if s["sample_id"]))
            if not experiments and not any(s.get("has_assembly") for s in samples):
                raise SequencingError("no_files", "该订单仍在测序中，尚无可下载结果")
            payload = {"type": ""}
            if kind in ("results", "combined"):
                payload["samplePrimerIds"] = ",".join(experiments)
            if kind in ("assembly", "combined"):
                payload["sampleIds"] = ",".join(sample_ids)
            if not experiments and kind == "results":
                raise SequencingError("no_files", "订单暂无已生成的测序反应文件")
            response = self.request("POST", "/lims/order/sequence/fileDownLoad", data=payload)
            file_id = str(response.get("data", {}).get("fileid", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
                raise SequencingError("schema_changed", "文件标识不符合预期")
            content = self.request("GET", "/downfile/" + file_id, binary=True)
        else:
            if kind == "combined":
                raise SequencingError("invalid_kind", "擎科请分别下载 results 和 assembly")
            if kind == "assembly":
                path = "/restapi/user-web/sequencing-reaction-work-orders/join-download"
                ids = [int(s["reaction_id"]) for s in samples]
            else:
                path = "/restapi/user-web/sequencing-orders/sequencing-reaction-work-orders/work-order-docs-download"
                ids = [int(order["order_id"])]
            content = self.request("POST", path, json=ids, binary=True)
        members = validate_zip(content)
        sha = hashlib.sha256(content).hexdigest()
        filename = f"{kind}_{sha[:16]}.zip"
        target = folder / filename
        tmp = target.with_suffix(".part")
        tmp.write_bytes(content)
        os.replace(tmp, target)
        record = {"kind": kind, "filename": filename, "sha256": sha, "bytes": len(content),
                  "downloaded_at": now(), "sample_signature": signature, "files": members,
                  "file_count": len(members)}
        manifest["archives"].append(record)
        write_json(index_path, manifest)
        return {"status": "downloaded", "order_number": number, "path": str(target), **record}


def status(provider: Provider):
    with Vendor(provider) as api:
        orders = api.orders()
    return {"provider": provider, "logged_in": True, "checked_at": now(),
            "order_count": len(orders), "latest_order": orders[0] if orders else None}


def local_files(provider="", order_number=""):
    result = []
    if provider and provider not in ("bgi", "tsingke"):
        raise SequencingError("invalid_provider", "provider 必须为 bgi 或 tsingke")
    for path in DATA.glob("*/*/manifest.json"):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if provider and manifest["provider"] != provider:
            continue
        if order_number and manifest["order"]["order_number"] != order_number:
            continue
        result.append({"provider": manifest["provider"], "order": manifest["order"],
                       "manifest_path": str(path),
                       "archives": [{**a, "path": str(path.parent / a["filename"])} for a in manifest["archives"]]})
    return result


def read_result(archive_path: str, member: str):
    path = Path(archive_path).resolve()
    if not path.is_relative_to(DATA) or path.suffix.lower() != ".zip" or not path.is_file():
        raise SequencingError("invalid_path", "只能读取本工具 data 目录中的 ZIP 文件")
    with zipfile.ZipFile(path) as archive:
        try:
            info = archive.getinfo(member)
        except KeyError:
            raise SequencingError("file_not_found", "压缩包中没有该文件，请先列出本地文件") from None
        if info.file_size > 10 * 1024**2:
            raise SequencingError("file_too_large", "单文件读取上限为 10 MiB")
        raw = archive.read(info)
    suffix = PurePosixPath(member).suffix.lower()
    if suffix == ".ab1":
        from .abi import read_basecalls
        try:
            seq, qualities = read_basecalls(raw)
        except (ValueError, UnicodeDecodeError):
            raise SequencingError("invalid_abi", "AB1 结构或序列/质量字段不完整") from None
        return {"filename": member, "format": "ABI", "length": len(seq), "sequence": seq,
                "n_count": seq.upper().count("N"), "q20_bases": sum(q >= 20 for q in qualities),
                "q30_bases": sum(q >= 30 for q in qualities),
                "quality_available": bool(qualities),
                "note": "质量计数来自原始 basecall；未执行质控剪切、拼接或突变判定。"}
    if suffix not in {".seq", ".fasta", ".fa", ".fna", ".txt"}:
        raise SequencingError("unsupported_format", "支持 AB1、SEQ、FASTA、TXT；PDF 请使用本地文件查看器")
    if len(raw) > 100000:
        raise SequencingError("file_too_large", "文本读取上限为 100 KB")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", errors="replace")
    return {"filename": member, "format": suffix.lstrip("."), "text": text}


def sync(provider: Provider, since="", until="", download=True):
    since = since or (datetime.now(CST).date() - timedelta(days=30)).isoformat()
    with Vendor(provider) as api:
        orders = api.orders(since, until)
        outcomes, all_samples = [], []
        for order in orders:
            try:
                samples = api.samples(order)
                all_samples.extend(samples)
                if download:
                    entry = api.download(order["order_id"], "combined" if provider == "bgi" else "results")
                    entry.pop("files", None)
                    outcomes.append(entry)
                else:
                    outcomes.append({"order_number": order["order_number"], "status": "listed", "sample_count": len(samples)})
            except SequencingError as exc:
                outcomes.append({"order_number": order["order_number"],
                                 "status": "pending" if exc.code == "no_files" else "error",
                                 "code": exc.code, "message": exc.message})
                if exc.code in ("not_logged_in", "network_error"):
                    break
            time.sleep(0.2)
    result = {"provider": provider, "checked_at": now(), "since": since, "until": until or None,
              "order_count": len(orders), "processed_order_count": len(outcomes),
              "sample_count": len(all_samples), "orders": orders, "samples": all_samples,
              "outcomes": outcomes, "complete": len(outcomes) == len(orders) and all(o["status"] not in ("error", "pending") for o in outcomes),
              "all_available_downloaded": bool(download) and len(outcomes) == len(orders) and all(o["status"] != "error" for o in outcomes)}
    path = DATA / provider / "latest_sync.json"
    write_json(path, result)
    return {"provider": provider, "checked_at": result["checked_at"], "complete": result["complete"],
            "all_available_downloaded": result["all_available_downloaded"],
            "order_count": len(orders), "sample_count": len(all_samples), "snapshot_path": str(path),
            "sample_results": dict(Counter(str(s.get("result")) for s in all_samples)),
            "outcomes": outcomes}
