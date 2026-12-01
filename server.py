# -*- coding: utf-8 -*-
"""(계)약한청년들 웹 서버 (FastAPI, 127.0.0.1:8091).

화면(로그인·메인·관리자)과 API를 제공한다.
- 인증: 회원가입·로그인 (JWT httpOnly 쿠키)
- 분석: 파일 업로드 → 텍스트 추출 → 조항별 판정(rag.pipeline.run) → 결과 저장
- 상담: 분석 리포트를 바탕으로 EXAONE이 답변
- 관리자: 사용자·파일 관리, 법령 개정 확인(lawwatch)
업로드 원본은 AES로 암호화해 DB에 저장하고, 보관 기한(기본 24시간)이 지나면 지운다.
"""
from __future__ import annotations

import json
import queue
import sys
import threading
from pathlib import Path

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from rag.auth import (
    assert_owner,
    clear_session_cookie,
    current_user,
    make_token,
    require_admin,
    require_user,
    set_session_cookie,
)
from rag.corpus import convert_law_nodes, load_corpus, propose_tags, write_records, write_tag_proposal
from rag.crypto_store import decrypt_bytes, encrypt_bytes
from rag.db import (
    create_user,
    get_file,
    get_review,
    init_db,
    insert_chat,
    insert_file,
    insert_review,
    list_chats,
    list_files_for_user,
    list_reviews,
    list_users,
    purge_expired_files,
    purge_file_blob,
    verify_user,
    file_ttl_minutes,
    parse_iso,
    utcnow,
)
from rag.domain import score_domain
from rag.extract import ExtractError, extract_bytes, locate_quotes_pdf
from rag.generate import ax_up
from rag.llm_router import chat_answer, is_switching
from rag.paths import SAMPLES, STD_ITEM_RULES
from rag.pii import mask_pii
from rag.pipeline import get_index, run
from rag.rate_limit import (
    check_analyze_user,
    check_signup_ip,
    record_analyze_user,
    record_signup_ip,
)
from rag.settings import get_analyze_model, gpt_enabled, model_label
from rag.split import split_contract

STATIC = APP / "static"
NO_CACHE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
app = FastAPI(title="계약서 RAG 리포트")
_PUBLIC = {
    "/api/health",
    "/api/auth/signup",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
}


@app.middleware("http")
async def disable_cache(request, call_next):
    """모든 응답에 캐시 금지 헤더를 붙인다(분석 결과가 브라우저 캐시에 남지 않게)."""
    response = await call_next(request)
    response.headers.update(NO_CACHE)
    return response


if STATIC.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


class AnalyzeIn(BaseModel):
    """/api/analyze 요청: text=계약서 텍스트, no_llm=검색만 할지, domain=LAB·LEASE·LOAN, file_id=업로드 파일 번호."""
    text: str
    no_llm: bool = False
    domain: str | None = None
    file_id: int | None = None


class DomainIn(BaseModel):
    """/api/domain 요청: 계약서 텍스트."""
    text: str


class SignupIn(BaseModel):
    """회원가입 요청: 아이디, 비밀번호, 생년월일."""
    login_id: str
    password: str
    birth_date: str


class LoginIn(BaseModel):
    """로그인 요청: 아이디, 비밀번호."""
    login_id: str
    password: str


class ChatIn(BaseModel):
    """AI 상담 요청: 어떤 분석 기록(review_id)에 대한 질문인지와 질문 내용."""
    review_id: int
    message: str


class ModelIn(BaseModel):
    """관리자 모델 설정 요청 (지금은 exaone만 허용)."""
    analyze_model: str


def _ensure_corpus() -> None:
    """법령 자료(corpus)가 비어 있으면 법령 원문에서 다시 만든다. 서버 시작 때 한 번 호출."""
    records, _skipped = load_corpus()
    if records:
        return
    converted, _skip = convert_law_nodes()
    write_records(converted)
    write_tag_proposal(propose_tags(converted, STD_ITEM_RULES))


def _ttl_loop() -> None:
    """1분마다 보관 기한이 지난 업로드 원본을 지운다(백그라운드 스레드)."""
    while True:
        try:
            purge_expired_files()
        except Exception:
            pass
        threading.Event().wait(60)


def _lawwatch_loop() -> None:
    """24시간마다 법령 개정 여부를 확인한다. 온라인 확인이 실패하면 저장된 자료로 확인하고, 시행일이 된 기준 카드 변경을 적용한다."""
    import time

    from rag.lawwatch.apply import activate_scheduled
    from rag.lawwatch.check import check_all

    while True:
        try:
            check_all(offline=False)
        except Exception:
            try:
                check_all(offline=True)
            except Exception:
                pass
        try:
            activate_scheduled()
        except Exception:
            pass
        time.sleep(24 * 3600)


@app.on_event("startup")
def startup() -> None:
    """서버 시작: DB 준비, 만료 파일 정리, 법령 자료 확인, 백그라운드 작업(원본 자동 삭제·법령 확인) 시작."""
    init_db()
    purge_expired_files()
    _ensure_corpus()
    t = threading.Thread(target=_ttl_loop, daemon=True)
    t.start()
    # 법령 확인: 실패해도 서버는 계속
    def _boot_check() -> None:
        try:
            from rag.lawwatch.check import check_all

            check_all(offline=False)
        except Exception:
            try:
                from rag.lawwatch.check import check_all

                check_all(offline=True)
            except Exception:
                pass

    threading.Thread(target=_boot_check, daemon=True).start()
    threading.Thread(target=_lawwatch_loop, daemon=True).start()


@app.get("/")
def index():
    """메인 화면 (static/index.html)."""
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)


@app.get("/login")
def login_page():
    """로그인 화면 (static/login.html)."""
    return FileResponse(STATIC / "login.html", headers=NO_CACHE)


@app.get("/admin")
def admin_page():
    """관리자 화면 (static/admin.html)."""
    return FileResponse(STATIC / "admin.html", headers=NO_CACHE)


@app.get("/api/health")
def health():
    """상태 점검: 법령 자료 개수, 임베딩 모델 상태, 판정 모델 서버 응답 여부.

    키 이름 ax·port(8082)는 A.X를 쓰던 때 이름이 남은 것이다. 실제 판정 모델은 EXAONE(8083).
    """
    records, skipped = load_corpus()
    embed_ok = False
    embed_error = None
    try:
        index, _ = get_index()
        embed_ok = index.embed.ok
        embed_error = index.embed.error
    except Exception as exc:
        embed_error = str(exc)[:200]
    return {
        "ax": ax_up(),
        "n_records": len(records),
        "n_skipped": len(skipped),
        "embed_ok": embed_ok,
        "embed_error": embed_error,
        "model": model_label(),
        "analyze_model": get_analyze_model(),
        "model_switching": is_switching(),
        "gpt_enabled": gpt_enabled(),
        "port": 8082,
        "sec_per_clause": 2.64,
        "file_ttl_minutes": file_ttl_minutes(),
    }


@app.post("/api/auth/signup")
def signup(body: SignupIn, response: Response, request: Request):
    """회원가입. 같은 IP에서 너무 자주 가입하면 막는다(429)."""
    ip = (request.client.host if request.client else "") or "unknown"
    lim = check_signup_ip(ip)
    if lim:
        return JSONResponse({"error": lim}, status_code=429)
    user, err = create_user(body.login_id, body.password, body.birth_date)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    record_signup_ip(ip)
    token = make_token(user)
    set_session_cookie(response, token)
    return {"ok": True, "user": user}


@app.post("/api/auth/login")
def login(body: LoginIn, response: Response):
    """아이디·비밀번호를 확인하고 로그인 쿠키(JWT, httpOnly)를 심는다."""
    user = verify_user(body.login_id, body.password)
    if not user:
        return JSONResponse({"error": "아이디 또는 비밀번호가 올바르지 않아요."}, status_code=401)
    token = make_token(user)
    set_session_cookie(response, token)
    return {"ok": True, "user": user}


@app.post("/api/auth/logout")
def logout(response: Response):
    """로그인 쿠키를 지운다."""
    clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(request: Request):
    """지금 로그인한 사용자 정보. 로그인 안 했으면 user=None."""
    user = current_user(request)
    if not user:
        return {"user": None}
    return {"user": user}


@app.post("/api/auth/password-help")
def password_help():
    """비밀번호 찾기: '관리자에게 문의하세요' 안내만 돌려준다."""
    return {"message": "관리자에게 문의하세요"}


@app.get("/api/reviews")
def reviews_list(request: Request):
    """내 분석 기록 목록."""
    user = require_user(request)
    return {"reviews": list_reviews(user["id"])}


@app.get("/api/reviews/{review_id}")
def reviews_get(review_id: int, request: Request):
    """분석 기록 하나: 리포트, 상담 내역, 원본 삭제 여부, 남은 보관 시간. 본인 기록만 볼 수 있다."""
    user = require_user(request)
    row = get_review(review_id)
    if not row:
        return JSONResponse({"error": "없음"}, status_code=404)
    assert_owner(user, row["user_id"])
    file_meta = get_file(row["file_id"]) if row.get("file_id") else None
    original_deleted = bool(file_meta and file_meta.get("deleted_at"))
    report = json.loads(row["report_json"] or "{}")
    chats = list_chats(review_id)
    ttl_left = None
    if file_meta and not file_meta.get("deleted_at"):
        try:
            exp = parse_iso(file_meta["expires_at"])
            ttl_left = max(0, int((exp - utcnow()).total_seconds()))
        except Exception:
            ttl_left = None
    return {
        "review": {
            "id": row["id"],
            "domain": row["domain"],
            "model": row["model"],
            "score": row["score"],
            "grade": row["grade"],
            "created_at": row["created_at"],
            "masked_text": row["masked_text"],
            "file_id": row["file_id"],
        },
        "report": report,
        "chats": chats,
        "original_deleted": original_deleted,
        "original_message": "원본은 보안 정책에 따라 삭제됐어요" if original_deleted else None,
        "ttl_seconds_left": ttl_left,
        "ttl_notice": f"업로드 원본은 {file_ttl_minutes()}분 뒤 자동 삭제돼요",
    }


@app.post("/api/chat")
def chat_api(body: ChatIn, request: Request):
    """AI 상담. 질문의 개인정보를 가린 뒤, 해당 분석 리포트를 바탕으로 EXAONE이 답하고 질문·답을 저장한다."""
    user = require_user(request)
    row = get_review(body.review_id)
    if not row:
        return JSONResponse({"error": "없음"}, status_code=404)
    assert_owner(user, row["user_id"])
    msg_m, _ = mask_pii(body.message or "")
    insert_chat(user_id=user["id"], review_id=body.review_id, role="user", content=msg_m)
    report = json.loads(row["report_json"] or "{}")
    answer = chat_answer(question=msg_m, report=report)
    insert_chat(user_id=user["id"], review_id=body.review_id, role="assistant", content=answer)
    return {"answer": answer}


@app.get("/api/admin/users")
def admin_users(request: Request):
    """관리자: 사용자 목록."""
    require_admin(request)
    return {"users": list_users()}


@app.get("/api/admin/users/{user_id}/files")
def admin_user_files(user_id: int, request: Request):
    """관리자: 한 사용자의 업로드 파일 목록 (파일명·상태만, 계약서 내용은 보여 주지 않음)."""
    require_admin(request)
    # 관리자는 파일명·상태만 (내용 없음)
    files = list_files_for_user(user_id)
    out = []
    for f in files:
        out.append(
            {
                "id": f["id"],
                "filename": f["filename"],
                "size": f["size"],
                "created_at": f["created_at"],
                "expires_at": f["expires_at"],
                "deleted_at": f["deleted_at"],
                "deleted_by": f["deleted_by"],
                "status": "deleted" if f.get("deleted_at") else "active",
            }
        )
    return {"files": out}


@app.post("/api/admin/files/{file_id}/delete")
def admin_delete_file(file_id: int, request: Request):
    """관리자: 업로드 원본을 바로 삭제한다."""
    require_admin(request)
    ok = purge_file_blob(file_id, deleted_by="admin")
    if not ok:
        return JSONResponse({"error": "없음"}, status_code=404)
    return {"ok": True}


@app.get("/api/admin/lawwatch")
def admin_lawwatch_status(request: Request):
    """관리자 법령 탭: 추적 중인 법령, 마지막 확인 결과, 기준 카드 버전과 변경 제안 목록."""
    require_admin(request)
    from pathlib import Path

    from rag.lawwatch.paths import CRITERIA_PROPOSALS, CRITERIA_VERSIONS, LAWWATCH_OUT
    from rag.lawwatch.store import list_laws, load_index

    latest = LAWWATCH_OUT / "latest_check.json"
    check = json.loads(latest.read_text(encoding="utf-8")) if latest.exists() else None
    versions = []
    if CRITERIA_VERSIONS.exists():
        for p in sorted(CRITERIA_VERSIONS.glob("*.yaml")):
            from rag.yamlutil import load as load_yaml

            data = load_yaml(p) or {}
            versions.append(
                {
                    "card_id": data.get("card_id") or p.stem,
                    "n": len(data.get("versions") or []),
                    "versions": [
                        {
                            "version": v.get("version"),
                            "effective_from": v.get("effective_from"),
                            "apply_rule": v.get("apply_rule"),
                        }
                        for v in (data.get("versions") or [])
                    ],
                }
            )
    proposals = []
    if CRITERIA_PROPOSALS.exists():
        for p in sorted(CRITERIA_PROPOSALS.glob("*.yaml"))[-30:]:
            from rag.yamlutil import load as load_yaml

            data = load_yaml(p) or {}
            validation = data.get("validation") or {}
            status = data.get("status") or ""
            body_ok = validation.get("body_ok")
            if body_ok is None and isinstance(validation.get("body"), dict):
                body_ok = validation["body"].get("ok")
            rule_ok = validation.get("rule_ok")
            if rule_ok is None and isinstance(validation.get("rule"), dict):
                rule_ok = validation["rule"].get("ok")
            if body_ok is False:
                status = "수동 수정 필요"
            elif body_ok and not (data.get("admin_apply_set")):
                status = status or "AI 초안 · 적용 기준은 관리자가 정해요"
            proposals.append(
                {
                    "file": p.name,
                    "card_id": data.get("card_id"),
                    "status": status,
                    "apply_rule": data.get("apply_rule"),
                    "rule_index": data.get("rule_index"),
                    "rule_quote": data.get("rule_quote"),
                    "ai_apply_rule": data.get("ai_apply_rule") or data.get("apply_rule_model") or data.get("apply_rule"),
                    "ai_rule_index": data.get("ai_rule_index")
                    if data.get("ai_rule_index") is not None
                    else data.get("rule_index_model", data.get("rule_index")),
                    "ai_rule_quote": data.get("ai_rule_quote") or data.get("rule_quote"),
                    "rule_candidates": data.get("rule_candidates") or [],
                    "reason": (data.get("reason") or "")[:200],
                    "validation_ok": validation.get("ok"),
                    "body_ok": body_ok,
                    "rule_ok": rule_ok,
                    "manual": body_ok is False,
                    "admin_apply_set": bool(data.get("admin_apply_set")),
                    "validation_errors": validation.get("errors") or [],
                }
            )
    changes = None
    for p in sorted(LAWWATCH_OUT.glob("*_changes.json"), reverse=True)[:1]:
        changes = json.loads(p.read_text(encoding="utf-8"))
    return {
        "check": check,
        "n_laws": len(list_laws()),
        "versions": versions,
        "proposals": proposals,
        "changes": changes,
    }


@app.post("/api/admin/lawwatch/check")
def admin_lawwatch_check(request: Request):
    """관리자 '지금 확인' 버튼: 법령 개정 여부를 바로 확인한다."""
    require_admin(request)
    from rag.lawwatch.check import check_all

    try:
        payload = check_all(offline=False)
    except Exception:
        payload = check_all(offline=True)
    return payload


class LawWatchFileIn(BaseModel):
    """관리자 법령 탭 요청: 변경 제안 파일, 사유, 카드 번호, 적용 규칙."""
    file: str | None = None
    reason: str | None = None
    card_id: str | None = None
    apply_rule: str | None = None
    rule_index: int | None = None


@app.post("/api/admin/lawwatch/set_apply_rule")
def admin_lawwatch_set_apply_rule(body: LawWatchFileIn, request: Request):
    """관리자: 기준 카드 변경 제안의 적용 규칙(언제부터 적용할지)을 정한다."""
    require_admin(request)
    from pathlib import Path

    from rag.lawwatch.apply import set_proposal_apply_rule
    from rag.lawwatch.paths import CRITERIA_PROPOSALS

    name = body.file or ""
    path = CRITERIA_PROPOSALS / Path(name).name
    if not path.exists():
        return JSONResponse({"error": "없음"}, status_code=404)
    if not body.apply_rule or body.rule_index is None:
        return JSONResponse({"error": "apply_rule과 rule_index 필요"}, status_code=400)
    user = current_user(request) or {}
    return set_proposal_apply_rule(
        path,
        apply_rule=body.apply_rule,
        rule_index=body.rule_index,
        who=str(user.get("login_id") or "admin"),
    )


@app.post("/api/admin/lawwatch/approve")
def admin_lawwatch_approve(body: LawWatchFileIn, request: Request):
    """관리자: 기준 카드 변경 제안을 승인해 카드에 반영한다."""
    require_admin(request)
    from pathlib import Path

    from rag.lawwatch.apply import approve_proposal
    from rag.lawwatch.paths import CRITERIA_PROPOSALS

    name = body.file or ""
    path = CRITERIA_PROPOSALS / Path(name).name
    if not path.exists():
        return JSONResponse({"error": "없음"}, status_code=404)
    user = current_user(request) or {}
    result = approve_proposal(
        path,
        who=str(user.get("login_id") or "admin"),
        admin_apply_rule=body.apply_rule,
        admin_rule_index=body.rule_index,
    )
    if result.get("ok") is False and result.get("error") == "not_approvable":
        return JSONResponse(result, status_code=400)
    return result


@app.post("/api/admin/lawwatch/reject")
def admin_lawwatch_reject(body: LawWatchFileIn, request: Request):
    """관리자: 기준 카드 변경 제안을 거절한다."""
    require_admin(request)
    from pathlib import Path

    from rag.lawwatch.apply import reject_proposal
    from rag.lawwatch.paths import CRITERIA_PROPOSALS

    name = body.file or ""
    path = CRITERIA_PROPOSALS / Path(name).name
    if not path.exists():
        return JSONResponse({"error": "없음"}, status_code=404)
    return reject_proposal(path, reason=body.reason or "")


@app.post("/api/admin/lawwatch/revert")
def admin_lawwatch_revert(body: LawWatchFileIn, request: Request):
    """관리자: 마지막으로 적용한 기준 카드 변경을 되돌린다."""
    require_admin(request)
    from rag.lawwatch.apply import revert_last

    user = current_user(request) or {}
    return revert_last(card_id=body.card_id, who=str(user.get("login_id") or "admin"))


@app.post("/api/settings/model")
def set_model(body: ModelIn, request: Request):
    """관리자: 판정 모델 설정. 지금은 EXAONE만 허용."""
    require_admin(request)
    m = (body.analyze_model or "").strip().lower()
    if m != "exaone":
        return JSONResponse({"error": "지금은 EXAONE만 사용할 수 있어요."}, status_code=400)
    import os

    os.environ["ANALYZE_MODEL"] = "exaone"
    return {"ok": True, "analyze_model": "exaone", "label": model_label("exaone"), "switching": is_switching()}


@app.get("/api/samples")
def samples(request: Request):
    """샘플 계약서 목록 (samples/*.txt 중 있는 파일만). 공개 저장소에는 samples가 없어 빈 목록이다."""
    require_user(request)
    titles = {
        "alba_cafe": "카페 알바 계약서",
        "clean_alba": "표준에 가까운 알바 계약서",
        "demo": "짧은 근로계약 예시",
        "oneroom_lease": "원룸 월세 계약서",
        "loan_toxic": "금전차용 독소 예시(LOAN-0037)",
    }
    items = []
    for path in sorted(SAMPLES.glob("*.txt")):
        items.append({"id": path.stem, "title": titles.get(path.stem, path.stem)})
    return {"samples": items}


@app.get("/api/samples/{name}")
def sample_text(name: str, request: Request):
    """샘플 계약서 본문. samples 폴더 밖 경로는 막는다."""
    require_user(request)
    path = (SAMPLES / f"{name}.txt").resolve()
    if path.parent != SAMPLES.resolve() or not path.exists():
        return {"text": ""}
    return {"text": path.read_text(encoding="utf-8")}


@app.post("/api/extract")
async def extract_api(request: Request, file: UploadFile = File(...)):
    """파일 업로드 → 텍스트 추출(PDF·HWP·HWPX·TXT).

    원본은 AES로 암호화해 DB에 저장하고(file_id 발급), 화면에는 개인정보를 가린 텍스트와
    계약서 종류 추정 결과를 돌려준다.
    """
    user = require_user(request)
    data = await file.read()
    try:
        result = extract_bytes(data, file.filename or "upload.bin")
    except ExtractError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    # 원본 암호화 저장
    nonce, ct = encrypt_bytes(data)
    file_id = insert_file(
        user_id=user["id"],
        filename=file.filename or "upload.bin",
        mime=file.content_type,
        size=len(data),
        enc_blob=ct,
        nonce=nonce,
    )
    pages = result.get("pages") or []
    joined = "\n".join(p.get("text") or "" for p in pages)
    masked, counts = mask_pii(joined)
    # 응답 텍스트는 마스킹본
    for p in pages:
        p["text"], _ = mask_pii(p.get("text") or "")
    domain = score_domain(masked)
    result["domain_guess"] = domain
    result["file_id"] = file_id
    result["masked_counts"] = counts
    result["ttl_minutes"] = file_ttl_minutes()
    result["ttl_notice"] = f"업로드 원본은 {file_ttl_minutes()}분 뒤 자동 삭제돼요"
    return result


@app.post("/api/domain")
def domain_api(body: DomainIn, request: Request):
    """텍스트로 계약서 종류(근로·임대차·차용)를 추정한다."""
    require_user(request)
    return score_domain(body.text or "")


@app.post("/api/locate")
async def locate_api(request: Request, file: UploadFile = File(...), quotes: str = Form("[]")):
    """PDF 안에서 인용 문장의 위치를 찾는다(결과 화면 형광펜용). 파일은 디스크에 저장하지 않는다."""
    require_user(request)
    data = await file.read()
    try:
        qlist = json.loads(quotes or "[]")
        if not isinstance(qlist, list):
            qlist = []
        qlist = [str(x) for x in qlist][:80]
        result = locate_quotes_pdf(data, qlist)
    except ExtractError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception as exc:
        return JSONResponse({"error": str(exc)[:300]}, status_code=400)
    return result


@app.post("/api/pdf_pages")
async def pdf_pages_api(request: Request, file: UploadFile = File(...), max_pages: int = Form(8)):
    """PDF 앞쪽 페이지(최대 12쪽)를 JPEG 이미지로 바꿔 돌려준다(결과 화면 미리보기용)."""
    require_user(request)
    import base64
    import fitz

    data = await file.read()
    if not data or data[:5] != b"%PDF-":
        return JSONResponse({"error": "PDF가 아닙니다."}, status_code=400)
    if len(data) > 10 * 1024 * 1024:
        return JSONResponse({"error": "파일은 10MB 이하여야 합니다."}, status_code=400)
    doc = fitz.open(stream=data, filetype="pdf")
    pages = []
    try:
        n = min(doc.page_count, max(1, min(int(max_pages or 8), 12)))
        for i in range(n):
            page = doc.load_page(i)
            pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
            jpg = pix.tobytes("jpeg")
            pages.append(
                {
                    "page": i + 1,
                    "width": pix.width,
                    "height": pix.height,
                    "data_url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode("ascii"),
                }
            )
    finally:
        doc.close()
    return {"n": len(pages), "pages": pages}


@app.get("/api/files/{file_id}/status")
def file_status(file_id: int, request: Request):
    """업로드 원본의 삭제 여부와 남은 보관 시간."""
    user = require_user(request)
    f = get_file(file_id)
    if not f:
        return JSONResponse({"error": "없음"}, status_code=404)
    assert_owner(user, f["user_id"])
    deleted = bool(f.get("deleted_at"))
    ttl_left = None
    if not deleted:
        try:
            ttl_left = max(0, int((parse_iso(f["expires_at"]) - utcnow()).total_seconds()))
        except Exception:
            ttl_left = None
    return {
        "id": f["id"],
        "filename": f["filename"],
        "deleted": deleted,
        "deleted_by": f.get("deleted_by"),
        "message": "원본은 보안 정책에 따라 삭제됐어요" if deleted else None,
        "ttl_seconds_left": ttl_left,
        "ttl_notice": f"업로드 원본은 {file_ttl_minutes()}분 뒤 자동 삭제돼요",
    }


@app.post("/api/split")
def split_api(body: AnalyzeIn, request: Request):
    """계약서 텍스트를 조항 단위로 나눈 결과(확인용)."""
    require_user(request)
    segs = split_contract(body.text or "")
    return {"n": len(segs), "segments": segs}


@app.post("/api/analyze")
def analyze(body: AnalyzeIn, request: Request):
    """계약서 분석.

    rag.pipeline.run을 별도 스레드에서 돌리고, 진행 상황(조항 분리 → 조항별 판정 → 완료)을
    SSE로 화면에 실시간 전송한다. 끝나면 가린 텍스트와 리포트를 분석 기록으로 저장한다.
    """
    user = require_user(request)
    lim = check_analyze_user(user["id"])
    if lim:
        return JSONResponse({"error": lim}, status_code=429)
    record_analyze_user(user["id"])
    text = body.text or ""
    domain = body.domain if body.domain in ("LAB", "LEASE", "LOAN") else None
    mode = get_analyze_model()

    def events():
        q: queue.Queue = queue.Queue()
        report_holder: dict = {}

        def on_event(kind: str, data: dict) -> None:
            if kind == "done":
                report_holder["report"] = data.get("report")
            q.put((kind, data))

        def worker() -> None:
            try:
                run(text, no_llm=body.no_llm, domain=domain, on_event=on_event)
            except Exception as exc:
                q.put(("error", {"message": str(exc)[:400]}))
            finally:
                q.put(None)

        threading.Thread(target=worker, daemon=True).start()
        yield _sse(
            "meta",
            {
                "model": model_label(mode),
                "analyze_model": mode,
                "no_llm": body.no_llm,
                "domain": domain,
                "demo_notice": "시연 모드: 개인정보를 가린 뒤 외부 AI(OpenAI)로 분석해요"
                if mode == "gpt"
                else None,
            },
        )
        while True:
            item = q.get()
            if item is None:
                break
            kind, data = item
            yield _sse(kind, data)

        # 검토 기록 저장 (마스킹 텍스트만)
        rep = report_holder.get("report") or {}
        masked = rep.get("masked_text") or mask_pii(text)[0]
        rid = insert_review(
            user_id=user["id"],
            file_id=body.file_id,
            domain=rep.get("domain") or domain,
            model=mode,
            masked_text=masked,
            report_json=json.dumps(rep, ensure_ascii=False),
            score=rep.get("score"),
            grade=rep.get("grade"),
        )
        yield _sse("saved", {"review_id": rid, "score": rep.get("score"), "grade": rep.get("grade")})

    return StreamingResponse(events(), media_type="text/event-stream")


def _sse(event: str, data: dict) -> str:
    """SSE(서버 → 브라우저 실시간 전송) 메시지 한 건을 만든다."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=8091, reload=False)
