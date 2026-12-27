#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extract.py / render.py 회귀 테스트 (stdlib unittest만 사용).

실행:  python3 -m unittest discover -s tests -v
각 테스트는 '실전 코드에서 놓쳤던 패턴'을 고정한다 — 해당 패턴이 다시 깨지면
실패해야 한다. fixtures/ 는 현업에서 흔한 React/Vue/Next.js 스타일로 작성한 소형 앱이다.
"""
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "reverse-prd" / "scripts"
FIX = pathlib.Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SCRIPTS))
import extract as x  # noqa: E402
import render  # noqa: E402

try:
    import markdown  # noqa: F401  렌더링 전용 선택 의존성
    HAS_MARKDOWN = True
except ImportError:
    HAS_MARKDOWN = False
needs_markdown = unittest.skipUnless(HAS_MARKDOWN, "markdown 미설치 — 렌더 검증 생략")


def facts(name):
    files = x.read_sources(FIX / name)
    routes = x.extract_routes(files)
    return {
        "files": files,
        "routes": routes,
        "comps": x.extract_components(files, routes),
        "apis": x.extract_api_calls(files),
        "consts": x.extract_constants(files),
        "rules": x.extract_rules(files),
        "trans": x.extract_transitions(files),
        "msgs": x.extract_messages(files),
        "state": x.extract_state(files),
        "integ": x.extract_integrations(files),
    }


def route_map(f):
    return {r["path"]: (r["component"], r["guard"]) for r in f["routes"]}


class ReactGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = facts("react-shop")

    def test_private_route_wrapper_is_a_guard(self):
        rm = route_map(self.f)
        # 회귀: PrivateRoute 래퍼를 가드로 인식 못해 전부 '공개'로 보고했었다
        self.assertEqual(rm["/orders"], ("OrderList", "login"))
        self.assertEqual(rm["/checkout"], ("Checkout", "login"))

    def test_role_guard_from_roles_prop(self):
        self.assertEqual(route_map(self.f)["/admin/users"], ("AdminUsers", "role:ADMIN"))

    def test_index_route_and_public_routes(self):
        rm = route_map(self.f)
        self.assertEqual(rm["/"], ("Home", "public"))
        self.assertEqual(rm["/login"], ("Login", "public"))

    def test_wildcard_redirect_is_not_a_component(self):
        rm = route_map(self.f)
        self.assertIn("*", rm)
        self.assertTrue(rm["*"][0].startswith("(리다이렉트"))

    def test_constants_are_not_components(self):
        names = {c["name"] for c in self.f["comps"]}
        self.assertNotIn("MIN_ORDER_AMOUNT", names)
        self.assertNotIn("BASE_SHIPPING", names)


class ReactMessages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = facts("react-shop")
        cls.texts = {m["text"]: m for m in cls.f["msgs"]}

    def test_toast_and_modal_messages_captured(self):
        # 회귀: antd message.*/Modal.* 문구가 하나도 수집되지 않았었다
        for t in ("이메일 또는 비밀번호를 확인해주세요.", "주문이 취소되었습니다.",
                  "결제하시겠습니까?", "회원을 삭제하시겠습니까?",
                  "주문 처리 중 오류가 발생했습니다. 잠시 후 다시 시도해주세요."):
            self.assertIn(t, self.texts)

    def test_template_literal_message_keeps_placeholder(self):
        self.assertIn("최소 주문금액은 {MIN_ORDER_AMOUNT.toLocaleString()}원입니다.", self.texts)

    def test_zod_messages_with_field_and_rule(self):
        m = self.texts["비밀번호는 8자 이상이어야 합니다."]
        self.assertEqual(m["kind"], "에러(검증)")
        self.assertIn(".min(8)", m["cond"])

    def test_message_condition_comes_from_enclosing_if(self):
        self.assertEqual(self.texts["최소 주문금액은 {MIN_ORDER_AMOUNT.toLocaleString()}원입니다."]["cond"],
                         "subtotal < MIN_ORDER_AMOUNT")

    def test_ternary_text_gets_condition(self):
        self.assertEqual(self.texts["무료"]["cond"], "shipping === 0")

    def test_no_code_fragments_as_ui_text(self):
        # 회귀: 제네릭/화살표/return ( 같은 코드 조각이 문구로 섞였었다
        for t in self.texts:
            self.assertNotIn(";", t)
            self.assertNotIn("http.get", t)
            self.assertNotIn("return", t)

    def test_commented_out_jsx_is_ignored(self):
        self.assertNotIn("구버전 삭제", self.texts)


class ReactLogicAndApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = facts("react-shop")

    def test_generic_typed_axios_calls(self):
        got = {(a["method"], a["endpoint"]) for a in self.f["apis"]}
        # 회귀: http.get<Order[]>("/v1/orders") 제네릭 호출을 놓쳤었다
        self.assertIn(("GET", "/v1/orders"), got)
        self.assertIn(("POST", "/v1/orders"), got)
        self.assertIn(("POST", "/v1/orders/{id}/cancel"), got)
        self.assertIn(("DELETE", "/v1/admin/users/{id}"), got)

    def test_commented_out_api_is_not_reported(self):
        self.assertNotIn("/api/old/legacy", {a["endpoint"] for a in self.f["apis"]})

    def test_business_rules_present(self):
        rules = {(r["kind"], r["condition"]) for r in self.f["rules"]}
        self.assertIn(("조건 계산", "total >= FREE_SHIPPING_OVER"), rules)
        self.assertIn(("값 매핑", "switch (grade)"), rules)
        self.assertIn(("입력 검증", "subtotal < MIN_ORDER_AMOUNT"), rules)
        self.assertIn(("접근 제어/이동", "!user"), rules)

    def test_switch_mapping_values(self):
        r = next(r for r in self.f["rules"] if r["kind"] == "값 매핑")
        self.assertIn('"VIP" → 0.1', r["effect"])

    def test_array_and_object_constants(self):
        c = {c["name"]: c["value"] for c in self.f["consts"]}
        self.assertEqual(c["CANCELABLE"], '["PAID", "PREPARING"]')
        self.assertIn("PAID", c["STATUS_LABEL"])
        self.assertEqual(c["MIN_ORDER_AMOUNT"], "10000")

    def test_transitions_template_ternary_and_links(self):
        t = {(x_["source"].split("/")[-1], x_["target"]) for x_ in self.f["trans"]}
        self.assertIn(("Login.tsx", "/admin/users"), t)      # 삼항
        self.assertIn(("Login.tsx", "/"), t)
        self.assertIn(("Checkout.tsx", "/orders"), t)        # 템플릿 리터럴 + 쿼리
        self.assertIn(("OrderList.tsx", "/products/:param"), t)  # <Link to=`…`>

    def test_flow_edges_are_attributed_to_real_screens(self):
        fl = x.build_flow_skeleton(self.f["routes"], self.f["trans"], self.f["comps"])
        edges = {(e["from"], e["to"]) for e in fl["edges"]}
        self.assertIn(("login", "admin_users"), edges)
        self.assertIn(("checkout", "orders"), edges)
        self.assertIn(("orders", "products_productId"), edges)
        ids = {n["id"] for n in fl["nodes"]}
        self.assertTrue({a for a, _ in edges} <= ids and {b for _, b in edges} <= ids)

    def test_state_shows_selector_and_excludes_router_hooks(self):
        hooks = {u["hook"] for u in self.f["state"]}
        self.assertNotIn("useNavigate", hooks)
        sel = [u["fields"] for u in self.f["state"] if u["hook"] == "useSelector"]
        self.assertTrue(any("s.cart.items" in s for s in sel))

    def test_integrations_scoped_package_and_tracking(self):
        svc = self.f["integ"]["service_deps"]
        self.assertIn("@sentry/react", svc)  # 회귀: 스코프 패키지가 'react'로 오인돼 누락
        self.assertIn("@tosspayments/payment-sdk", svc)
        self.assertNotIn("antd", svc)
        ev = {(t["event"], t["tool"]) for t in self.f["integ"]["tracking"]}
        self.assertIn(("purchase", "react-ga"), ev)


class VueRouterAndScriptSetup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = facts("vue-shop")

    def test_meta_guards(self):
        rm = route_map(self.f)
        # 회귀: meta.requiresAuth / meta.role 을 못 읽어 전부 '공개'였다
        self.assertEqual(rm["/mypage"][1], "login")
        self.assertEqual(rm["/admin"][1], "role:admin")
        self.assertEqual(rm["/login"][1], "public")

    def test_vue_files_are_components(self):
        c = {c["name"]: c["analyzed"] for c in self.f["comps"]}
        self.assertTrue(c["LoginView"])

    def test_script_setup_validation_messages(self):
        t = {m["text"]: m for m in self.f["msgs"]}
        self.assertEqual(t["아이디를 입력하세요"]["cond"], "!id.value")
        self.assertEqual(t["비밀번호는 6자 이상"]["cond"], "pw.value.length < 6")

    def test_vue_disabled_and_redirect_rules(self):
        kinds = {(r["kind"], r["condition"]) for r in self.f["rules"]}
        self.assertIn(("동작 차단", "!id || !pw"), kinds)
        self.assertTrue(any(k == "접근 제어/이동" for k, _ in kinds))


class NextFileRouting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = facts("next-shop")

    def test_app_router_pages(self):
        rm = route_map(self.f)
        # 회귀: app/ 파일 기반 라우팅이 라우트 0개로 나왔다
        self.assertIn("/", rm)
        self.assertIn("/cart", rm)
        self.assertIn("/products/:id", rm)

    def test_middleware_matcher_marks_guard_for_manual_check(self):
        self.assertEqual(route_map(self.f)["/cart"][1], "custom")
        self.assertEqual(route_map(self.f)["/products/:id"][1], "public")

    def test_push_with_custom_variable_name(self):
        self.assertIn(("app/cart/page.tsx", "/checkout"),
                      {(t["source"], t["target"]) for t in self.f["trans"]})


class Distribution(unittest.TestCase):
    """설치·업로드가 깨지면 스크립트가 아무리 맞아도 쓸 수 없다."""
    def test_plugin_manifests_point_at_real_skills(self):
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(market["plugins"][0]["name"], plugin["name"])
        for path in plugin["skills"]:
            self.assertTrue((ROOT / path / "SKILL.md").is_file(), path)

    def test_upload_zips_follow_claude_ai_rules(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([sys.executable, str(ROOT / "tools" / "package.py"), d],
                           capture_output=True, check=True)
            for skill in ("reverse-spec", "reverse-prd"):
                with zipfile.ZipFile(pathlib.Path(d) / f"{skill}.zip") as z:
                    names = z.namelist()
                    md = z.read(f"{skill}/SKILL.md").decode("utf-8")
                # 최상위는 스킬 폴더 하나, 실행에 필요한 파일은 모두 포함
                self.assertEqual({n.split("/")[0] for n in names}, {skill})
                for f in ("LICENSE", "reference.md", "scripts/extract.py", "scripts/flowgen.py",
                          "scripts/render.py"):
                    self.assertIn(f"{skill}/{f}", names)
                self.assertFalse([n for n in names if "__pycache__" in n])
                front = md.split("---\n")[1]
                self.assertEqual(set(re.findall(r"^([A-Za-z][\w-]*):", front, re.M)),
                                 {"name", "description", "allowed-tools"})
                self.assertIn("Bash(python3 */scripts/extract.py *)", front)
                self.assertNotIn("${CLAUDE_SKILL_DIR}", md)
                self.assertNotIn("$ARGUMENTS", md)


class NextMiddleware(unittest.TestCase):
    """middleware가 걸리는 화면·API가 '공개'로 적히면 보호 정책이 빠진 문서가 된다."""
    APP = {"package.json": '{"dependencies": {"next": "14"}}',
           "app/dashboard/page.tsx": "export default function Dashboard() { return <div/> }",
           "app/login/page.tsx": "export default function Login() { return <div/> }",
           "app/api/users/route.ts": "export async function GET() { return Response.json({}) }"}
    MW = "export function middleware(req) { if (!req.cookies.get('t')) return Response.redirect(req.url) }\n"

    def project(self, extra):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for name, src in {**self.APP, **extra}.items():
            f = pathlib.Path(d.name) / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(src, encoding="utf-8")
        return pathlib.Path(d.name)

    def guards(self, extra):
        files = x.read_sources(self.project(extra))
        return {r["path"]: r["guard"] for r in x.extract_routes(files)}

    def matched(self, matcher):
        g = self.guards({"middleware.ts": self.MW + "export const config = { matcher: %s }\n" % matcher})
        return {path for path, guard in g.items() if guard == "custom"}

    def test_without_matcher_every_route_needs_manual_check(self):
        g = self.guards({"middleware.ts": self.MW})
        self.assertEqual(set(g.values()), {"custom"}, g)

    def test_unreadable_matcher_counts_as_all_routes(self):
        self.assertEqual(self.matched("PROTECTED"), {"/dashboard", "/login", "/api/users"})

    def test_api_matcher_marks_api_handlers(self):
        self.assertEqual(self.matched("['/dashboard/:path*', '/api/:path*']"), {"/dashboard", "/api/users"})

    def test_negative_lookahead_excludes_paths(self):
        self.assertEqual(self.matched("['/((?!api|login|_next/static|favicon.ico).*)']"), {"/dashboard"})

    def test_redux_middleware_is_not_next_middleware(self):
        g = self.guards({"src/store/middleware.ts": "export const logger = () => (n) => (a) => n(a)\n"})
        self.assertEqual(set(g.values()), {"public"}, g)

    def test_monorepo_middleware_applies_to_its_own_app_only(self):
        other = "export default function Home() { return <div/> }"
        g = self.guards({"apps/web/src/middleware.ts": self.MW, "apps/web/src/app/me/page.tsx": other})
        self.assertEqual((g["/me"], g["/dashboard"]), ("custom", "public"), g)

    def test_api_table_shows_middleware_guard(self):
        root = self.project({"middleware.ts": self.MW})
        out = root / "facts.md"
        subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(root), "--output", str(out)],
                       capture_output=True, check=True)
        row = next(l for l in out.read_text(encoding="utf-8").splitlines() if l.startswith("| /api/users |"))
        self.assertIn("수동 확인", row)


class CommentStripper(unittest.TestCase):
    def test_glob_and_url_inside_strings_survive(self):
        out = x._strip_comments('const m = ["/admin/*"]; const u = "https://a.com/x";\nfetch("/api/ok")')
        self.assertIn('"/admin/*"', out)
        self.assertIn("https://a.com/x", out)
        self.assertIn('fetch("/api/ok")', out)

    def test_block_and_jsx_comments_removed_line_count_kept(self):
        src = '/* a\nfetch("/api/dead")\n*/\n<div>{/* <b>죽은</b> */}<p>산</p></div>'
        out = x._strip_comments(src)
        self.assertNotIn("dead", out)
        self.assertNotIn("죽은", out)
        self.assertIn("산", out)
        self.assertEqual(out.count("\n"), src.count("\n"))

    def test_api_annotation_comment_preserved(self):
        self.assertIn("// POST /api/x", x._strip_comments("await f(); // POST /api/x"))

    def test_apostrophe_in_text_does_not_swallow_following_lines(self):
        out = x._strip_comments("<p>Don't</p>\n// dead\nfetch('/api/a')")
        self.assertNotIn("dead", out)
        self.assertIn("/api/a", out)

    def test_multiline_html_comment_in_vue(self):
        out = x._strip_comments("<!--\n<button>죽은</button>\n-->\n<p>산</p>", markup=True)
        self.assertNotIn("죽은", out)
        self.assertIn("산", out)


class SecretsAndMisc(unittest.TestCase):
    def test_toss_and_jwt_patterns_detected_without_leaking_value(self):
        with tempfile.TemporaryDirectory() as d:
            key = "test_" + "sk_" + "A" * 20  # 소스에 리터럴 키를 남기지 않기 위해 조합
            (pathlib.Path(d) / "pay.ts").write_text(f'const k = "{key}";', encoding="utf-8")
            found = x.extract_secret_findings(pathlib.Path(d))
            self.assertEqual(len(found), 1)
            self.assertIn("토스", found[0]["pattern"])
            self.assertNotIn(key, json.dumps(found, ensure_ascii=False))

    def test_test_and_story_files_are_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            p = pathlib.Path(d)
            (p / "A.tsx").write_text('export default function A(){return <p>실제</p>}', encoding="utf-8")
            (p / "A.test.tsx").write_text('<p>테스트전용</p>', encoding="utf-8")
            (p / "A.stories.tsx").write_text('<p>스토리전용</p>', encoding="utf-8")
            self.assertEqual(sorted(x.read_sources(p)), ["A.tsx"])

    def test_deterministic_output(self):
        a = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(FIX / "react-shop")],
                           capture_output=True, text=True).stdout
        b = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(FIX / "react-shop")],
                           capture_output=True, text=True).stdout
        self.assertEqual(a, b)
        self.assertIn("| /orders | OrderList | 🔒 로그인 |", a)

    def test_table_cells_with_newlines_do_not_break_tables(self):
        t = x.md_table(["a"], [["줄1\n줄2"]])
        self.assertEqual(len(t.splitlines()), 3)


class SkillWorkflow(unittest.TestCase):
    """SKILL.md의 명령을 그대로 실행한다 — 출력 폴더가 아직 없는 상태(스킬의 실제 상황)."""

    def test_step1_to_flowgen_into_missing_output_dir(self):
        with tempfile.TemporaryDirectory() as d:
            out = pathlib.Path(d) / "reverse-prd-output"  # 존재하지 않음
            r = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(FIX / "react-shop"),
                                "--output", str(out / "_facts.md"),
                                "--emit-flow", str(out / "_flow.json")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            r = subprocess.run([sys.executable, str(SCRIPTS / "flowgen.py"),
                                "--input", str(out / "_flow.json"),
                                "--output", str(out / "sub" / "_flow.svg")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue((out / "sub" / "_flow.svg").read_text(encoding="utf-8").startswith("<svg"))

    def test_frontmatter_is_valid_and_matches_dirname(self):
        import re
        for sk in ("reverse-prd", "reverse-spec"):
            t = (ROOT / sk / "SKILL.md").read_text(encoding="utf-8")
            fm = re.match(r"^---\n(.*?)\n---\n", t, re.S)
            self.assertIsNotNone(fm, sk)
            self.assertIn(f"name: {sk}\n", fm.group(1))
            self.assertIn("description:", fm.group(1))
            self.assertIn("scripts/extract.py", fm.group(1))  # allowed-tools 패턴


class RealWorldCommunityApp(unittest.TestCase):
    """실제 프로젝트 대조에서 드러난 결함 유형을 고정한다 (팩토리 axios, 전역 메뉴,
    시간 표시 문구, 컴포넌트 안 정책 목록, 미사용 파일 등)."""

    @classmethod
    def setUpClass(cls):
        cls.f = facts("community-app")
        cls.apis = {(a["method"], a["endpoint"]): a for a in cls.f["apis"]}
        cls.msgs = {m["text"]: m for m in cls.f["msgs"]}
        cls.rules = {(r["kind"], r["condition"]): r for r in cls.f["rules"]}
        cls.trans = {(t["source"].split("/")[-1], t["target"]) for t in cls.f["trans"]}

    def test_api_paths_include_factory_base_url(self):
        for key in (("GET", "/api/comments/posts/{postId}"), ("POST", "/api/comments/create"),
                    ("POST", "/api/posts/create"), ("DELETE", "/api/posts/delete/{id}"),
                    ("POST", "/api/bookmarks/{postId}/toggle")):
            self.assertIn(key, self.apis)
        self.assertEqual(self.apis[("POST", "/api/posts/create")]["server"],
                         "http://api.example.test:8000")

    def test_api_url_held_in_variable(self):
        self.assertIn(("GET", "/api/posts/list?page={page}"), self.apis)

    def test_spaced_jsx_attribute_link(self):
        self.assertIn(("NavBar.jsx", "/Me"), self.trans)
        self.assertIn(("NavBar.jsx", "/chat"), self.trans)

    def test_external_redirects_and_back_navigation(self):
        self.assertIn(("SignIn.jsx", "http://api.example.test:8000/api/oauth2/authorization/kakao"), self.trans)
        self.assertIn(("createClient.js", "http://app.example.test/expired"), self.trans)
        self.assertIn(("Header.jsx", "(뒤로가기)"), self.trans)

    def test_target_without_route_is_flagged(self):
        flags = {t["target"]: t.get("missing_route", False) for t in self.f["trans"]}
        self.assertTrue(flags["/chat"])
        self.assertFalse(flags["/Me"])      # 대소문자만 다른 경로는 같은 라우트
        self.assertFalse(flags["/signin"])
        self.assertFalse(flags["/posts/new"])

    def test_flow_has_child_component_and_global_menu_edges(self):
        fl = x.build_flow_skeleton(self.f["routes"], self.f["trans"], self.f["comps"], self.f["files"])
        edges = {(e["from"], e["to"]) for e in fl["edges"]}
        self.assertIn(("root", "posts_new"), edges)     # 자식 컴포넌트(WriteButton)의 이동
        self.assertIn(("_global", "me"), edges)         # <Routes> 바깥 메뉴
        self.assertIn(("me", "signIn"), edges)

    def test_existing_sources_are_not_reported_as_unknown(self):
        comps = {c["name"]: c for c in self.f["comps"]}
        for n in ("CommentApi", "PostApi", "App"):
            self.assertTrue(comps[n]["analyzed"], n)
        self.assertNotIn("LogoIcon", comps)

    def test_display_strings_are_not_errors_or_validation(self):
        self.assertNotIn("에러", self.msgs["{diff}초 전"]["kind"])
        for (kind, cond), r in self.rules.items():
            if cond.startswith("diff <"):
                self.assertNotEqual(kind, "입력 검증", cond)

    def test_css_values_and_boilerplate_are_not_messages(self):
        for t in ("2px solid #000", "1px solid #ccc", "chip chip-active", "React App",
                  "You need to enable JavaScript to run this app."):
            self.assertNotIn(t, self.msgs)

    def test_custom_prop_message_and_condition(self):
        self.assertEqual(self.msgs["등록되었습니다."]["cond"], "open")

    def test_alert_conditions_distinguish_success_failure_and_else(self):
        self.assertIn("성공", self.msgs["삭제되었습니다."]["cond"])
        self.assertIn("실패", self.msgs["삭제에 실패했습니다."]["cond"])
        self.assertEqual(self.msgs["북마크가 해제되었습니다."]["cond"], "!(on)")

    def test_success_notice_is_not_input_validation(self):
        self.assertNotIn(("입력 검증", "on"), self.rules)

    def test_policy_lists_and_numbers_inside_components(self):
        c = {c["name"]: c["value"] for c in self.f["consts"]}
        self.assertIn("욕설", c["reportReasons"])
        self.assertIn("요리", c["categories"])
        self.assertEqual(c["pageSize"], "20")

    def test_guard_rules_without_message(self):
        self.assertIn(("입력 조건", "text.trim()"), self.rules)
        self.assertIn(("중복 실행 방지", "isLiking"), self.rules)
        self.assertIn(("범위 제한", "next.length <= 8"), self.rules)
        req = next(r for (k, _), r in self.rules.items() if k == "필수 입력")
        self.assertIn("확인 필요", req["effect"])

    def test_boilerplate_branches_are_skipped(self):
        self.assertFalse([r for r in self.f["rules"] if "reportWebVitals" in r["source"]])

    def test_storage_keys_replace_media_query_noise(self):
        hooks = {u["hook"] for u in self.f["state"]}
        self.assertNotIn("useMediaQuery", hooks)
        st = {u["hook"]: u["fields"] for u in self.f["state"]}
        self.assertIn('localStorage["user_id"]', st)
        self.assertIn("저장하는 코드 미발견", st['localStorage["userId"]'])
        self.assertNotIn("미발견", st['localStorage["user_id"]'])

    def test_unreachable_files_are_marked_not_dropped(self):
        self.assertEqual(x.unreachable_files(self.f["files"]), ["src/legacy/OldList.jsx"])
        out = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(FIX / "community-app")],
                             capture_output=True, text=True).stdout
        row = next(l for l in out.splitlines() if "옛 화면 안내입니다." in l)
        self.assertIn("미사용 추정", row)
        self.assertIn("## 1-K. AI/LLM 연동 감지", out)
        section = out.split("## 1-L. 진입점에서 도달하지 않는 파일")[1]
        self.assertIn("`src/legacy/OldList.jsx`", section)


class SecretsNeverPrinted(unittest.TestCase):
    """실코드 검증: FIREBASE_CONFIG 상수를 옮기면서 apiKey 값이 사실 표에 그대로 찍혔다."""

    def test_no_secret_value_reaches_any_output(self):
        # 소스에 리터럴 키를 남기지 않도록 조합해 만든다
        google = "AIza" + "B" * 35
        plain = "s3cr3t-" + "v" * 16
        app = (
            "const FIREBASE_CONFIG = { apiKey: '%s', projectId: 'demo' };\n"
            "const OPTIONS = { clientSecret: '%s' };\n"
            "const API_TOKEN = '%s';\n"
            "const secretList = ['%s', 'b'];\n"
            "if (mode === 'x') { alert('키는 %s 입니다'); }\n"
            "fetch('/api/items?key=%s');\n"
            "window.location.href = 'https://example.test/?token=%s';\n"
        ) % (google, plain, plain, google, google, google, google)
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / "app.js").write_text(app, encoding="utf-8")
            r = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), d,
                                "--emit-flow", str(root / "out" / "f.json")], capture_output=True, text=True)
            everything = r.stdout + r.stderr + (root / "out" / "f.json").read_text(encoding="utf-8")
        for value in (google, plain):
            self.assertNotIn(value, everything)
        self.assertIn("[REDACTED]", r.stdout)
        self.assertIn("demo", r.stdout)  # 비밀이 아닌 값은 남는다


class VanillaAppNoise(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.d.name)
        (root / "tests").mkdir()
        (root / "tools").mkdir()
        (root / "index.html").write_text('<div></div><script src="app.js"></script>', encoding="utf-8")
        (root / "app.js").write_text(
            "async function save() {\n"
            "  const { error } = await db.save();\n"
            "  if (error) { toast('저장 실패'); return; }\n"
            "}\n"
            "if (item) { item.innerHTML = render(item); }\n"
            "const y = Math.min(m, H - (shortScreen ? 0 : 96));\n", encoding="utf-8")
        (root / "tests" / "run.mjs").write_text("fetch('/from-test');", encoding="utf-8")
        (root / "tools" / "migrate.mjs").write_text("fetch('/from-tool');", encoding="utf-8")
        self.files = x.read_sources(root)

    def tearDown(self):
        self.d.cleanup()

    def test_test_directories_are_skipped_and_tools_marked_unused(self):
        self.assertNotIn("tests/run.mjs", self.files)
        self.assertEqual(x.unreachable_files(self.files), ["tools/migrate.mjs"])

    def test_request_failure_is_not_input_validation(self):
        kinds = {(r["kind"], r["condition"]) for r in x.extract_rules(self.files)}
        self.assertIn(("실패 처리", "error"), kinds)
        self.assertNotIn(("입력 검증", "error"), kinds)

    def test_validation_message_in_else_branch_becomes_a_rule(self):
        rules = x.extract_rules({"a.jsx": "if (file.type.startsWith('image/')) { keep(file); } "
                                          "else { alert('이미지 파일만 업로드할 수 있습니다.'); }"})
        self.assertIn(("입력 검증", "!(file.type.startsWith('image/'))"),
                      [(r["kind"], r["condition"]) for r in rules])

    def test_dom_assignment_is_not_a_rule_and_ternary_condition_is_balanced(self):
        rules = x.extract_rules(self.files)
        self.assertFalse([r for r in rules if "innerHTML" in r["effect"]])
        self.assertIn("shortScreen", [r["condition"] for r in rules if r["kind"] == "조건 계산"])


class CoverageWarnings(unittest.TestCase):
    """표에 없는 것이 '없는 것'으로 읽히면 안 되는 두 경우 (실코드 검증)."""

    def _warnings(self, tree):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            for name, body in tree.items():
                (root / name).write_text(body, encoding="utf-8")
            return " ".join(x.coverage_warnings(root, x.read_sources(root)))

    def test_mostly_unsupported_language(self):
        self.assertIn("지원 범위 밖", self._warnings(
            {"index.html": "<p>x</p>", "a.rs": "", "b.rs": ""}))

    def test_sdk_data_access(self):
        self.assertIn("app.js", self._warnings(
            {"app.js": "const s = await getDocs(collection(db, 'places'));"}))

    def test_quiet_for_plain_frontend(self):
        self.assertEqual("", self._warnings({"app.js": "fetch('/api/a'); Array.from('ab');"}))


class FlowLayout(unittest.TestCase):
    def test_disconnected_nodes_do_not_make_an_unreadably_wide_diagram(self):
        import re
        import flowgen
        nodes = [{"id": f"n{i}", "label": f"화면 {i}", "guard": "public"} for i in range(14)]
        svg = flowgen.build_svg({"nodes": nodes, "edges": [{"from": "n0", "to": "n1"}], "entry": ["n0"]})
        w, h = map(float, re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
        self.assertLess(w, 1100)
        self.assertLess(w / h, 3)


class MergedFromMain(unittest.TestCase):
    """main 브랜치에서 가져온 동작: AI 연동 감지, 크기 상한, 적대적 입력, HTML 정화."""

    def test_ai_signals_in_the_example_app(self):
        out = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(ROOT / "examples" / "ai-support-bot")],
                             capture_output=True, text=True, check=True).stdout
        section = out.split("## 1-K. AI/LLM 연동 감지")[1]
        for found in ("`openai`", "`gpt-4o-mini`", "`src/prompts/systemPrompt.ts`", "`src/evals/chatbot.eval.ts`"):
            self.assertIn(found, section)

    def _facts(self, tree, target=""):
        with tempfile.TemporaryDirectory() as d:
            for name, text in tree.items():
                path = pathlib.Path(d) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            return subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(pathlib.Path(d) / target)],
                                  capture_output=True, text=True, check=True).stdout

    def test_ai_sdk_in_a_workspace_manifest_is_reported(self):
        out = self._facts({"package.json": '{"workspaces": ["packages/*"]}',
                           "packages/chat/package.json": '{"dependencies": {"openai": "^4"}}',
                           "packages/empty/package.json": '{"dependencies": null}',
                           "packages/chat/src/a.ts": "export const A = 1;"})
        self.assertIn("`openai`", out.split("## 1-K. AI/LLM 연동 감지")[1])

    def test_single_file_target_ignores_its_neighbours(self):
        out = self._facts({"src/a.ts": "export const A = 1;", "src/prompts/system.ts": "export const P = 1;",
                           "src/evals/x.eval.ts": "export const E = 1;",
                           "src/one.py": "x = 1", "src/two.py": "x = 2"}, "src/a.ts")
        self.assertNotIn("prompts/", out)
        self.assertNotIn("eval.ts", out)
        self.assertNotIn("추출 범위 경고", out)

    def test_single_unsupported_file_is_still_warned_about(self):
        out = self._facts({"target.py": "x = 1", "other.py": "x = 2"}, "target.py")
        self.assertIn("지원 범위 밖 코드가 대부분이다", out)
        self.assertIn("`.py` 1개 / 분석한 소스 0개", out)

    def test_project_under_a_build_directory_keeps_its_prompt_files(self):
        out = self._facts({"build/app/src/prompts/system.ts": "export const P = 1;",
                           "build/app/dist/prompts/copy.js": "export const P = 1;"}, "build/app")
        section = out.split("## 1-K. AI/LLM 연동 감지")[1]
        self.assertIn("`src/prompts/system.ts`", section)
        self.assertNotIn("dist/prompts", section)

    def test_oversized_single_file_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            big = pathlib.Path(d) / "big.js"
            big.write_text("a" * (x.MAX_FILE_BYTES + 1), encoding="utf-8")
            done = subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), str(big)],
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 1)

    def test_repeated_unclosed_prefixes_finish_quickly(self):
        """닫히지 않는 괄호가 반복되면 이차식으로 느려져 멈춘 것처럼 보였다(수정 전 20초 초과)."""
        units = ("<Route ", "<Route path={", "fetch(", "if (", "disabled={", "min={1} ",
                 "axios.get(", "alert(", "export default ")
        for unit in units:
            with tempfile.TemporaryDirectory() as d:
                (pathlib.Path(d) / "a.jsx").write_text(unit * 4000, encoding="utf-8")
                subprocess.run([sys.executable, str(SCRIPTS / "extract.py"), d],
                               capture_output=True, timeout=15, check=True)

    @needs_markdown
    def test_scripts_and_event_handlers_are_stripped(self):
        out = render.build_html('<script>alert(1)</script>\n\n<img src="x" onerror="alert(2)">\n\n'
                                '<a href="javascript:alert(3)">go</a>', "t", "#000")
        for bad in ("<script", "onerror", 'href="javascript:'):
            self.assertNotIn(bad, out)


class Render(unittest.TestCase):
    @needs_markdown
    def test_long_paths_stay_inside_the_pdf_page(self):
        try:
            from weasyprint import HTML
        except ImportError:
            self.skipTest("weasyprint 미설치")
        path = "`src/component/Community/VeryLongComponentFileNameNumberOne.jsx`"
        row = ["MSG-101", "게시물이 북마크에 추가되었습니다!", "확인(alert)", "`updatedBookmarkStatus`", path]
        # 6열: 셀 여백만 144px라, 끊기지 않는 값이 여러 열에 있으면 A4를 넘었다 (실제 문서의 행)
        wide = [["M-049", "신고 사유를 선택해주세요.", "확인(alert)", "`!selectedReason`", "`PostDetail.jsx`", ""],
                ["M-085", "주소 업데이트에 실패했습니다.", "확인(alert)", "`실패 시(catch)`",
                 "`ProfileChangePage.jsx`", "도달 불가"],
                ["M-091", "지역명을 검색하세요", "placeholder", "-", "`RegionSelector.jsx`", "화면 오류(F-01)"]]
        for header, cells in ((["ID", "문구", "유형", "노출 조건", "근거 파일"], [row]),
                              (["ID", "문구", "유형", "노출 조건", "파일", "비고"], wide)):
            md = x.md_table(header, cells)
            doc = HTML(string=render.build_html(md, "t", "#2c2c2c")).render()
            for page in doc.pages:
                for box in page._page_box.descendants():
                    if getattr(box, "element_tag", None) == "table" and hasattr(box, "position_x"):
                        self.assertLessEqual(box.position_x + box.width, page.width - 40, header)

    @needs_markdown
    def test_html_and_pdf_both_generated(self):
        with tempfile.TemporaryDirectory() as d:
            md = pathlib.Path(d) / "b.md"
            md.write_text("# 제목\n\n| a | b |\n|---|---|\n| 1 | 2 |\n", encoding="utf-8")
            r = subprocess.run([sys.executable, str(SCRIPTS / "render.py"), "--input", str(md),
                                "--outdir", d, "--name", "t"], capture_output=True, text=True)
            names = sorted(p.suffix for p in pathlib.Path(d).iterdir() if p.name.startswith("t_"))
            # 회귀: WeasyPrint>=68 에서 PDF가 죽으면서 HTML까지 못 만들었다
            self.assertIn(".html", names, r.stderr)
            try:
                import weasyprint  # noqa: F401
            except ImportError:
                self.skipTest("weasyprint 미설치 — PDF 검증 생략")
            self.assertIn(".pdf", names, r.stderr)
            self.assertEqual(r.returncode, 0, r.stderr)

    @needs_markdown
    def test_pdf_failure_does_not_block_html(self):
        with tempfile.TemporaryDirectory() as d:
            md = pathlib.Path(d) / "b.md"
            md.write_text("# t\n", encoding="utf-8")
            code = (
                "import sys; sys.path.insert(0, %r); import render\n"
                "def boom(*a, **k): raise RuntimeError('pango missing')\n"
                "render.render_pdf = boom\n"
                "sys.argv = ['render.py', '--input', %r, '--outdir', %r, '--name', 't']\n"
                "sys.exit(render.main())\n" % (str(SCRIPTS), str(md), d))
            r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
            self.assertTrue(any(p.suffix == ".html" for p in pathlib.Path(d).iterdir()))
            self.assertIn("PDF 생성 실패", r.stderr)

    @needs_markdown
    def test_wrap_points_do_not_break_link_addresses(self):
        url = "https://example.test/very/long/path/here"
        html = render.build_html(f"| a |\n|---|\n| [{url}]({url}) |", "t", "#000")
        self.assertIn(f'href="{url}"', html)
        self.assertIn("/<wbr>long", html)  # 화면 글자에는 줄바꿈 지점이 남는다

    def test_only_font_hosts_are_fetched(self):
        for url in ("file:///etc/passwd", "http://169.254.169.254/latest/", "https://example.com/font.css",
                    "http://fonts.googleapis.com/css"):
            with self.assertRaises(ValueError, msg=url):
                render._check_pdf_fetch_url(url)
        render._check_pdf_fetch_url("https://fonts.googleapis.com/css2?family=Noto+Sans+KR")


if __name__ == "__main__":
    unittest.main()
