#!/usr/bin/env python3
"""단가의 배신 — Playwright E2E 검증.

데스크톱(1440×900)과 모바일(390×844)에서 실제로 한 판을 끝까지 플레이하며
정답/오답 판정, 콤보·절약액 누적, 영수증 비교, 엔딩 등급, 결과 복사,
localStorage 최고 기록 유지(reload), 콘솔 에러 0, 외부 요청 0, 레이아웃을 확인한다.

실행:
    python3 tests/test_e2e.py
스크린샷: SHRINK_SHOTS_DIR (기본 /workspace/downloads/shrink-price-shots)
"""
import http.server
import json
import os
import pathlib
import re
import socketserver
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS_DIR = pathlib.Path(os.environ.get("SHRINK_SHOTS_DIR", "/workspace/downloads/shrink-price-shots"))
ART_DIR = ROOT / "test-artifacts"
SHOTS_DIR.mkdir(parents=True, exist_ok=True)
ART_DIR.mkdir(parents=True, exist_ok=True)

# 이 실행 환경에는 Chromium 런타임 라이브러리가 .browser-libs에 따로 풀려 있다. 일반 PC에는 없어도 된다.
_LOCAL_LIBS = pathlib.Path("/workspace/.browser-libs")
if _LOCAL_LIBS.exists():
    _paths = [
        str(_LOCAL_LIBS / "usr" / "lib" / "x86_64-linux-gnu"),
        str(_LOCAL_LIBS / "lib" / "x86_64-linux-gnu"),
    ]
    _cur = os.environ.get("LD_LIBRARY_PATH")
    os.environ["LD_LIBRARY_PATH"] = ":".join(_paths + ([_cur] if _cur else []))

from playwright.sync_api import sync_playwright  # noqa: E402

REQUIRED_CATS = ["과자", "우유", "휴지", "라면", "참치", "커피", "세제", "초콜릿", "물티슈", "식빵"]
UNIT_LABEL = {"g": "100g당", "ml": "100ml당", "sheet": "1매당"}
UNIT_HINT = {"g": "100g", "ml": "100ml", "sheet": "1매"}

PASS = 0
FAILS = []
REPORT = {"checks": [], "shots": [], "suites": {}}


def check(cond, label, detail=""):
    global PASS
    if cond:
        PASS += 1
        REPORT["checks"].append({"ok": True, "label": label})
    else:
        FAILS.append(f"{label} — {detail}")
        REPORT["checks"].append({"ok": False, "label": label, "detail": detail})
        print(f"  [FAIL] {label} — {detail}")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    def log_message(self, *a):
        pass


def start_server():
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), QuietHandler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def shot(page, name, selector=None, full_page=False):
    path = SHOTS_DIR / name
    if selector:
        page.locator(selector).screenshot(path=str(path))
    else:
        page.screenshot(path=str(path), full_page=full_page)
    REPORT["shots"].append(str(path))
    return str(path)


def fmt_kr(n):
    return f"{int(round(n)):,}"


def run_suite(browser, base, cfg):
    name = cfg["name"]
    vp = cfg["viewport"]
    plan = cfg["plan"]  # True = 정답 고르기
    print(f"\n=== {name} {vp['width']}x{vp['height']} ===")
    suite = {"viewport": vp, "rounds": []}
    REPORT["suites"][name] = suite

    ctx = browser.new_context(
        viewport=vp,
        device_scale_factor=cfg.get("dsf", 1),
        is_mobile=cfg.get("is_mobile", False),
        has_touch=cfg.get("is_mobile", False),
        locale="ko-KR",
    )
    try:
        ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    except Exception:
        pass
    page = ctx.new_page()
    console_errors, page_errors, requests = [], [], []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: page_errors.append(str(e)))
    page.on("request", lambda r: requests.append(r.url))

    page.goto(f"{base}/index.html?test=1", wait_until="load")
    page.wait_for_selector("#screenStart.is-active")
    page.wait_for_timeout(250)

    # ---------- 시작 화면 ----------
    title = page.title()
    check("단가의 배신" in title, f"[{name}] title에 게임 이름", title)
    h1 = page.locator("#heroTitle").inner_text()
    check("단가의" in h1 and "배신" in h1, f"[{name}] 히어로 타이틀", h1)
    best_text = page.locator("#bestCard").inner_text()
    check("아직 기록이 없어요" in best_text, f"[{name}] 첫 방문 최고 기록 빈 상태", best_text)
    check(page.locator("#btnStart").is_visible(), f"[{name}] 시작 버튼 표시")
    ov = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    check(ov <= 1, f"[{name}] 시작 화면 가로 오버플로 0", f"overflow={ov}px")
    shot(page, f"{name}-01-start.png")
    shot(page, f"{name}-01-start-full.png", full_page=True)

    # 폰트·터치 크기
    fs_title = page.evaluate("parseFloat(getComputedStyle(document.getElementById('heroTitle')).fontSize)")
    fs_lead = page.evaluate("parseFloat(getComputedStyle(document.querySelector('.hero-lead')).fontSize)")
    btn_h = page.locator("#btnStart").bounding_box()["height"]
    check(fs_title >= (50 if cfg.get("is_mobile", False) else 56), f"[{name}] 히어로 타이틀 큰 글씨", f"{fs_title}px")
    check(fs_lead >= 16, f"[{name}] 리드 본문 가독 크기", f"{fs_lead}px")
    check(btn_h >= 56, f"[{name}] 시작 버튼 터치 높이 ≥56px", f"{btn_h}px")

    # 풀 데이터 무결성 (첫 스위트에서만)
    if name == "desktop":
        pool = page.evaluate("window.__game.poolStats()")
        suite["pool"] = pool
        check(len(pool) >= 12, f"[{name}] 상품 쌍 12개 이상", str(len(pool)))
        check(all(p["rate"] > 0 for p in pool), f"[{name}] 모든 쌍 배신율 > 0", json.dumps([p for p in pool if p["rate"] <= 0], ensure_ascii=False))
        check(all(p["saved"] > 0 for p in pool), f"[{name}] 모든 쌍 절약액 > 0", json.dumps([p for p in pool if p["saved"] <= 0], ensure_ascii=False))
        units = sorted({p["unit"] for p in pool})
        check(units == ["g", "ml", "sheet"], f"[{name}] 단위 3종(g/ml/매) 모두 사용", str(units))
        cats = {p["cat"] for p in pool}
        missing = [c for c in REQUIRED_CATS if c not in cats]
        check(not missing, f"[{name}] 필수 카테고리 10종 포함", f"missing={missing}")
        grades = page.evaluate("[[10,'장보기 달인'],[9,'장보기 달인'],[8,'장보기 달인'],[7,'알뜰 계산기'],[6,'알뜰 계산기'],[5,'단가 견습생'],[4,'단가 견습생'],[3,'쉬운 호구'],[2,'쉬운 호구'],[1,'호구 탈출기'],[0,'호구 탈출기']].map(([c,n]) => window.__game.gradeFor(c,10) === n)")
        check(all(grades), f"[{name}] 등급 경계 11개 케이스", str(grades))

    # ---------- 게임 시작 ----------
    page.click("#btnStart")
    page.wait_for_selector("#screenRound.is-active")
    page.wait_for_timeout(200)
    check(page.locator("#roundTotal").inner_text() == "10", f"[{name}] 총 10라운드", page.locator("#roundTotal").inner_text())
    check(page.locator("#cards .product-card").count() == 2, f"[{name}] 라운드마다 상품 카드 2장")

    round_logs = []
    prev = {"saved": 0, "combo": 0, "correct": 0, "bestCombo": 0}
    shot_done = {"round": False, "correct": False, "wrong": False, "sheet": False}
    total_rounds = len(plan)

    for i in range(total_rounds):
        page.wait_for_selector("#screenRound.is-active")
        page.wait_for_function(f"window.__game.state.index === {i}")
        page.wait_for_timeout(120)
        ans = page.evaluate("window.__game.answer")
        check(ans is not None and ans["index"] in (0, 1), f"[{name}] R{i+1} 정답 인덱스 유효", str(ans))

        if i == 0 and not shot_done["round"]:
            ov = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            check(ov <= 1, f"[{name}] 라운드 화면 가로 오버플로 0", f"overflow={ov}px")
            card_boxes = [page.locator(f"#cards .product-card[data-index='{k}']").bounding_box() for k in (0, 1)]
            check(all(b and b["width"] > 120 and b["height"] > 180 for b in card_boxes), f"[{name}] 카드 2장 나란히 표시", str(card_boxes))
            fs_name = page.evaluate("parseFloat(getComputedStyle(document.querySelector('.card-name')).fontSize)")
            fs_price = page.evaluate("parseFloat(getComputedStyle(document.querySelector('.card-price')).fontSize)")
            fs_prompt = page.evaluate("parseFloat(getComputedStyle(document.getElementById('promptTitle')).fontSize)")
            check(fs_name >= (16 if cfg.get("is_mobile", False) else 20), f"[{name}] 상품명 글씨 크기", f"{fs_name}px")
            check(fs_price >= (24 if cfg.get("is_mobile", False) else 32), f"[{name}] 가격 글씨 크기", f"{fs_price}px")
            check(fs_prompt >= (27 if cfg.get("is_mobile", False) else 36), f"[{name}] 질문 제목 글씨 크기", f"{fs_prompt}px")
            check(page.locator("#unitHint").inner_text().lower() == UNIT_HINT[ans["unit"]], f"[{name}] 단가 기준 안내 일치", page.locator("#unitHint").inner_text())
            shot(page, f"{name}-02-round1.png")
            shot_done["round"] = True

        # 표시된 가격표/용량 텍스트가 데이터와 일치하는지 (카드에 정답을 흘리지 않는지도 함께: data-answer 없음)
        has_answer_attr = page.evaluate("!!document.querySelector('#cards [data-betrayer], #cards [data-answer], #cards [data-correct]')")
        check(not has_answer_attr, f"[{name}] R{i+1} 카드 DOM에 정답 노출 없음")

        want_correct = plan[i]
        pick = ans["index"] if want_correct else 1 - ans["index"]
        page.locator(f"#cards .product-card[data-index='{pick}']").click()
        page.wait_for_function("document.getElementById('sheetLayer').classList.contains('open')", timeout=3000)
        page.wait_for_timeout(120)

        st = page.evaluate("window.__game.state")
        exp_correct = prev["correct"] + (1 if want_correct else 0)
        exp_combo = prev["combo"] + 1 if want_correct else 0
        exp_best = max(prev["bestCombo"], exp_combo)
        exp_saved = prev["saved"] + (ans["saved"] if want_correct else 0)
        check(st["correct"] == exp_correct and st["combo"] == exp_combo and st["saved"] == exp_saved and st["bestCombo"] == exp_best,
              f"[{name}] R{i+1} 상태 누적(정답·콤보·절약)",
              f"got={st['correct']},{st['combo']},{st['saved']},{st['bestCombo']} exp={exp_correct},{exp_combo},{exp_saved},{exp_best}")

        # 카드 판정 표시
        betray_cls = page.locator(f"#cards .product-card[data-index='{ans['index']}']").get_attribute("class") or ""
        honest_cls = page.locator(f"#cards .product-card[data-index='{1 - ans['index']}']").get_attribute("class") or ""
        check("is-betrayer" in betray_cls and "is-honest" in honest_cls, f"[{name}] R{i+1} 배신/정직 카드 강조", f"{betray_cls} | {honest_cls}")
        check(page.locator(f"#cards .product-card[data-index='{ans['index']}'] .stamp-betray.show").count() == 1, f"[{name}] R{i+1} '배신' 도장 표시")
        check(page.locator(f"#cards .product-card[data-index='{1-ans['index']}'] .stamp-honest.show").count() == 1, f"[{name}] R{i+1} '정직' 도장 표시")
        picked_count = page.locator("#cards .product-card.is-picked").count()
        picked_is_right = page.locator(f"#cards .product-card.is-picked[data-index='{pick}']").count() == 1
        check(picked_count == 1 and picked_is_right, f"[{name}] R{i+1} 내 선택 표시", f"count={picked_count}")

        # 판정 시트
        head_cls = page.locator("#verdictHead").get_attribute("class") or ""
        title_txt = page.locator("#verdictTitle").inner_text()
        if want_correct:
            check(" ok" in head_cls and "정답" in title_txt, f"[{name}] R{i+1} 정답 판정 문구", f"{head_cls} / {title_txt}")
            if exp_combo >= 2:
                check(f"{exp_combo}연속 콤보" in title_txt, f"[{name}] R{i+1} 연속 콤보 표시", title_txt)
        else:
            check(" no" in head_cls and "오답" in title_txt, f"[{name}] R{i+1} 오답 판정 문구", f"{head_cls} / {title_txt}")

        rate_dom = page.locator("#betrayRate").inner_text().strip()
        check(rate_dom == ans["rateText"], f"[{name}] R{i+1} 배신율 자동 계산 표시", f"{rate_dom} vs {ans['rateText']}")
        check(page.locator("#honestUnit").inner_text().strip() == ans["honestUnitText"], f"[{name}] R{i+1} 정직 상품 단가", f"{page.locator('#honestUnit').inner_text()} vs {ans['honestUnitText']}")
        check(page.locator("#betrayUnit").inner_text().strip() == ans["betrayerUnitText"], f"[{name}] R{i+1} 배신 상품 단가", f"{page.locator('#betrayUnit').inner_text()} vs {ans['betrayerUnitText']}")
        check(page.locator("#honestUnitLabel").inner_text().strip() == UNIT_LABEL[ans["unit"]] and page.locator("#betrayUnitLabel").inner_text().strip() == UNIT_LABEL[ans["unit"]],
              f"[{name}] R{i+1} 단가 기준 라벨", page.locator("#honestUnitLabel").inner_text())
        check(ans['honestTotal'] in page.locator("#honestSub").inner_text(), f"[{name}] R{i+1} 정직 상품 총량 환산", page.locator("#honestSub").inner_text())
        check(ans['betrayerTotal'] in page.locator("#betraySub").inner_text(), f"[{name}] R{i+1} 배신 상품 총량 환산", page.locator("#betraySub").inner_text())
        exp_save_txt = f"+{fmt_kr(ans['saved'])}원" if want_correct else "0원"
        check(page.locator("#receiptSave").inner_text().strip() == exp_save_txt, f"[{name}] R{i+1} 라운드 절약액 표시", f"{page.locator('#receiptSave').inner_text()} vs {exp_save_txt}")
        check(page.locator("#verdictSave").inner_text().strip().endswith(exp_save_txt), f"[{name}] R{i+1} 시트 헤더 절약액", page.locator("#verdictSave").inner_text())
        check(len(page.locator("#receiptNote").inner_text().strip()) >= 10, f"[{name}] R{i+1} 해설 문구 표시")
        check(page.locator("#comboVal").inner_text().strip() == str(exp_combo), f"[{name}] R{i+1} HUD 콤보 갱신", page.locator("#comboVal").inner_text())
        check(page.locator("#savedVal").inner_text().strip() == f"{fmt_kr(exp_saved)}원", f"[{name}] R{i+1} HUD 절약액 갱신", page.locator("#savedVal").inner_text())
        next_label = page.locator("#btnNext").inner_text().strip()
        want_next = "영수증 보기" if i == total_rounds - 1 else "다음 상품 보기"
        check(want_next in next_label, f"[{name}] R{i+1} 다음 버튼 라벨", next_label)

        if i == 0 and want_correct and not shot_done["correct"]:
            page.wait_for_timeout(420)
            shot(page, f"{name}-03-verdict-correct.png")
            shot(page, f"{name}-03-verdict-correct-sheet.png", selector="#verdictSheet")
            shot_done["correct"] = True
        if (not want_correct) and not shot_done["wrong"]:
            page.wait_for_timeout(420)
            shot(page, f"{name}-04-verdict-wrong.png")
            shot(page, f"{name}-04-verdict-wrong-sheet.png", selector="#verdictSheet")
            shot_done["wrong"] = True

        round_logs.append({"round": i + 1, "id": ans["id"], "cat": ans["cat"], "unit": ans["unit"], "rate": ans["rate"],
                           "saved": ans["saved"], "picked": pick, "correct": want_correct, "title": title_txt,
                           "honestUnit": ans["honestUnitText"], "betrayerUnit": ans["betrayerUnitText"]})
        prev = {"saved": exp_saved, "combo": exp_combo, "correct": exp_correct, "bestCombo": exp_best}

        page.click("#btnNext")
        if i < total_rounds - 1:
            page.wait_for_function("!document.getElementById('sheetLayer').classList.contains('open')")
            page.wait_for_function(f"window.__game.state.index === {i + 1}")
        else:
            page.wait_for_selector("#screenEnd.is-active")

    suite["rounds"] = round_logs

    # ---------- 엔딩 ----------
    page.wait_for_timeout(250)
    st = page.evaluate("window.__game.state")
    exp_grade = cfg["expect_grade"]
    grade_txt = page.locator("#gradeName").inner_text().strip()
    check(grade_txt == exp_grade, f"[{name}] 엔딩 등급", f"{grade_txt} vs {exp_grade}")
    check(page.locator("#endCorrect").inner_text().strip() == f"{prev['correct']}/10", f"[{name}] 엔딩 맞힌 개수", page.locator("#endCorrect").inner_text())
    check(page.locator("#endCombo").inner_text().strip() == f"{prev['bestCombo']}연속", f"[{name}] 엔딩 최고 연속", page.locator("#endCombo").inner_text())
    check(page.locator("#endSaved").inner_text().strip() == f"{fmt_kr(prev['saved'])}원", f"[{name}] 엔딩 총 절약액", page.locator("#endSaved").inner_text())
    check(len(page.locator("#gradeLine").inner_text().strip()) >= 10, f"[{name}] 엔딩 한 줄 평")
    items = page.locator("#endItems .end-item")
    check(items.count() == 10, f"[{name}] 영수증 라인 10개", str(items.count()))
    check(page.locator("#endItems .end-item.ok").count() == prev["correct"], f"[{name}] 영수증 정답 라인 수", str(page.locator("#endItems .end-item.ok").count()))
    check(page.locator("#endItems .end-item.miss").count() == 10 - prev["correct"], f"[{name}] 영수증 오답 라인 수")
    check(page.locator("#newRecord").is_visible() and "FIRST RECORD" in page.locator("#newRecord").inner_text(), f"[{name}] 첫 기록 배지", page.locator("#newRecord").inner_text())
    best_line = page.locator("#endBest").inner_text()
    check(f"{prev['correct']}/10" in best_line and "총 1판" in best_line, f"[{name}] 엔딩 최고 기록 줄", best_line)
    ov = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    check(ov <= 1, f"[{name}] 엔딩 화면 가로 오버플로 0", f"overflow={ov}px")
    shot(page, f"{name}-05-ending.png")
    shot(page, f"{name}-05-ending-full.png", full_page=True)
    shot(page, f"{name}-05-ending-receipt.png", selector=".end-paper")

    # ---------- 결과 복사 ----------
    page.click("#btnCopy")
    page.wait_for_selector("#toast.show", timeout=2000)
    toast_txt = page.locator("#toast").inner_text()
    check("복사" in toast_txt, f"[{name}] 복사 토스트", toast_txt)
    share_text = page.evaluate("window.__game.shareText()")
    clip = ""
    try:
        clip = page.evaluate("navigator.clipboard.readText()")
    except Exception as e:
        clip = f"<err {e}>"
    check(clip == share_text, f"[{name}] 클립보드 내용 = 결과 텍스트", f"clip={clip[:60]!r}")
    check("단가의 배신" in share_text and exp_grade in share_text and f"{prev['correct']}/10" in share_text and "shrink-price" in share_text,
          f"[{name}] 결과 텍스트 구성", share_text[:80].replace("\n", " / "))
    check(share_text.count("○") + share_text.count("✕") == 10, f"[{name}] 결과 텍스트 라운드 10줄")
    suite["shareText"] = share_text

    # ---------- reload 후 최고 기록 유지 ----------
    page.reload(wait_until="load")
    page.wait_for_selector("#screenStart.is-active")
    page.wait_for_timeout(200)
    best_text2 = page.locator("#bestCard").inner_text()
    check(f"{prev['correct']}/10" in best_text2 and f"{fmt_kr(prev['saved'])}원" in best_text2.replace(" ", "") and f"{prev['bestCombo']}연속" in best_text2.replace(" ", "") and "총 1판" in best_text2,
          f"[{name}] reload 후 최고 기록 카드 유지", best_text2.replace("\n", " | "))
    stored = page.evaluate("JSON.parse(localStorage.getItem('shrink-price-best-v1'))")
    check(stored and stored["bestCorrect"] == prev["correct"] and stored["bestSaved"] == prev["saved"] and stored["bestCombo"] == prev["bestCombo"] and stored["plays"] == 1,
          f"[{name}] localStorage 저장값", json.dumps(stored, ensure_ascii=False))
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_timeout(120)
    shot(page, f"{name}-06-start-record.png")
    suite["stored"] = stored

    # ---------- 데스크톱: 두 번째 판(전부 오답) → 최고 기록 유지 & 최하위 등급 ----------
    if name == "desktop" and cfg.get("second_game"):
        page.click("#btnStart")
        page.wait_for_selector("#screenRound.is-active")
        for i in range(10):
            page.wait_for_function(f"window.__game.state.index === {i}")
            page.wait_for_timeout(60)
            ans = page.evaluate("window.__game.answer")
            page.locator(f"#cards .product-card[data-index='{1 - ans['index']}']").click()
            page.wait_for_function("document.getElementById('sheetLayer').classList.contains('open')", timeout=3000)
            if i == 0:
                check("호구" not in page.locator("#verdictTitle").inner_text() and "오답" in page.locator("#verdictTitle").inner_text(), f"[{name}] 2판 첫 오답 표시")
            page.click("#btnNext")
            if i < 9:
                page.wait_for_function(f"window.__game.state.index === {i + 1}")
            else:
                page.wait_for_selector("#screenEnd.is-active")
        page.wait_for_timeout(200)
        check(page.locator("#gradeName").inner_text().strip() == "호구 탈출기", f"[{name}] 2판 전부 오답 → 호구 탈출기", page.locator("#gradeName").inner_text())
        check(not page.locator("#newRecord").is_visible(), f"[{name}] 2판은 NEW RECORD 아님")
        best2 = page.locator("#endBest").inner_text()
        check(f"{prev['correct']}/10" in best2 and "총 2판" in best2, f"[{name}] 2판 후 최고 기록 유지", best2)
        stored2 = page.evaluate("JSON.parse(localStorage.getItem('shrink-price-best-v1'))")
        check(stored2["bestCorrect"] == prev["correct"] and stored2["bestSaved"] == prev["saved"] and stored2["plays"] == 2, f"[{name}] 2판 후 저장값", json.dumps(stored2, ensure_ascii=False))
        shot(page, f"{name}-08-ending-second.png", selector=".end-paper")
        page.click("#btnHome")
        page.wait_for_selector("#screenStart.is-active")
        check("총 2판" in page.locator("#bestCard").inner_text(), f"[{name}] 홈 최고 기록 카드 유지")

    # ---------- 콘솔 에러 0 / 외부 요청 0 ----------
    ext = [u for u in requests if not (u.startswith(base) or u.startswith("data:"))]
    check(len(console_errors) == 0, f"[{name}] 콘솔 에러 0", str(console_errors[:3]))
    check(len(page_errors) == 0, f"[{name}] 페이지 에러 0", str(page_errors[:3]))
    check(len(ext) == 0, f"[{name}] 외부 요청 0", str(ext[:5]))
    suite["consoleErrors"] = console_errors
    suite["pageErrors"] = page_errors
    suite["externalRequests"] = ext
    suite["requestCount"] = len(requests)
    check(len(requests) > 0, f"[{name}] 요청 기록 수집 동작", str(len(requests)))

    ctx.close()


def main():
    srv, base = start_server()
    print("serving:", ROOT, "->", base)
    desktop = {
        "name": "desktop",
        "viewport": {"width": 1440, "height": 900},
        "plan": [True, True, False, True, True, True, False, True, True, True],
        "expect_grade": "장보기 달인",
        "dsf": 1,
        "second_game": True,
    }
    mobile = {
        "name": "mobile",
        "viewport": {"width": 390, "height": 844},
        "plan": [True, True, False, True, True, True, True, True, True, True],
        "expect_grade": "장보기 달인",
        "dsf": 2,
        "is_mobile": True,
    }
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--font-render-hinting=none"])
        try:
            run_suite(browser, base, desktop)
            run_suite(browser, base, mobile)
        finally:
            browser.close()
    srv.shutdown()

    REPORT["pass"] = PASS
    REPORT["fails"] = FAILS
    (ART_DIR / "test-report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding="utf-8")
    (SHOTS_DIR / "test-report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRESULT: {PASS} passed · {len(FAILS)} failed · shots in {SHOTS_DIR}")
    if FAILS:
        for f in FAILS:
            print(" -", f)
        sys.exit(1)


if __name__ == "__main__":
    main()
