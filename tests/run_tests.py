#!/usr/bin/env python3
"""
T³ 減法實驗室 - 自動化靜態檢查與核心單元測試
執行方式：python3 tests/run_tests.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX_HTML = os.path.join(ROOT, "index.html")
DB_GS = os.path.join(ROOT, "db.gs")
SW_JS = os.path.join(ROOT, "sw.js")
MANIFEST_JSON = os.path.join(ROOT, "manifest.json")


def find_js_engine():
    jsc = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
    if os.path.exists(jsc):
        return ("jsc", jsc)
    node = shutil.which("node")
    if node:
        return ("node", node)
    raise RuntimeError("找不到 JavaScript 執行引擎（jsc 或 node）。")


def run_js(code):
    engine_type, engine_path = find_js_engine()
    if engine_type == "node":
        wrapper = "const print = (...a) => console.log(...a);\n" + code
    else:
        wrapper = code
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write(wrapper)
        tmp_path = tf.name
    try:
        proc = subprocess.run([engine_path, tmp_path], capture_output=True, text=True, timeout=15)
        return proc.returncode, proc.stdout, proc.stderr
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def extract_index_script(html):
    m = re.search(r"<script>([\s\S]*)</script>", html)
    if not m:
        raise AssertionError("index.html 找不到內嵌 <script> 區塊")
    return m.group(1)


class TestRunner:
    def __init__(self):
        self.passed = 0
        self.failed = 0

    def test(self, name, fn):
        try:
            fn()
            self.passed += 1
            print(f"  ✅ {name}")
        except Exception as e:
            self.failed += 1
            print(f"  ❌ {name}\n     ↳ {e}")


def main():
    runner = TestRunner()
    print("🧪 開始執行 T³ 減法實驗室自動化測試...\n")

    with open(INDEX_HTML, "r", encoding="utf-8") as f:
        html = f.read()
    script = extract_index_script(html)

    # ==========================================================
    # 1. 語法與 PWA 設定檔檢查
    # ==========================================================
    print("[1/3] 語法與 PWA 設定檢查")

    def test_js_syntax():
        files = [("index.html <script>", script)]
        if os.path.exists(SW_JS):
            with open(SW_JS, "r", encoding="utf-8") as f:
                files.append(("sw.js", f.read()))
        if os.path.exists(DB_GS):
            with open(DB_GS, "r", encoding="utf-8") as f:
                files.append(("db.gs", f.read()))
        checks = "\n".join([f"new Function({json.dumps(src)});" for _, src in files])
        rc, out, err = run_js(checks + '\nprint("OK");')
        if rc != 0 or "OK" not in out:
            raise AssertionError(f"JS 語法錯誤：{err or out}")

    def test_manifest_and_icons():
        with open(MANIFEST_JSON, "r", encoding="utf-8") as f:
            mf = json.load(f)
        for key in ("name", "short_name", "start_url", "display", "icons"):
            assert key in mf, f"manifest.json 缺少必要欄位: {key}"
        assert mf.get("display") == "standalone", "manifest.json display 應為 standalone"
        assert "orientation" not in mf, "manifest.json 不應寫死 orientation（應跟隨手機系統旋轉設定）"
        for icon in mf["icons"]:
            icon_rel = icon["src"].lstrip("./")
            icon_path = os.path.join(ROOT, icon_rel)
            assert os.path.exists(icon_path), f"找不到圖示檔案：{icon_rel}"

    runner.test("index.html / db.gs / sw.js 語法正確", test_js_syntax)
    runner.test("manifest.json 格式、系統旋轉設定與 App 圖示檔案存在", test_manifest_and_icons)

    # ==========================================================
    # 2. HTML / JS 靜態完整性檢查（防拼字與未定義函式）
    # ==========================================================
    print("\n[2/3] HTML / JS 靜態完整性檢查")

    defined_funcs = set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", script))
    # 也收集 const/let/var 箭頭函式或函式變數
    defined_vars = set(re.findall(r"(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=", script))
    all_defined = defined_funcs | defined_vars

    def test_html_inline_handlers():
        # 擷取 HTML 標籤中的 onclick / oninput / onchange（僅掃描 <script> 之前）
        html_body = html[: html.index("<script>")]
        handlers = re.findall(r'\bon(?:click|input|change)="([^"]+)"', html_body)
        ignore = {
            "event", "this", "document", "window", "alert", "confirm", "prompt",
            "console", "parseFloat", "parseInt", "Number", "String", "Math",
            "encodeURIComponent", "decodeURIComponent", "setTimeout", "bootstrap",
            "navigator", "location", "localStorage", "sessionStorage", "Object",
            "Array", "JSON", "Date", "Boolean"
        }
        missing = set()
        for h in handlers:
            # 找出獨立函式呼叫（排除 .method() 成員呼叫）
            for m in re.finditer(r'(?<![.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\s*\(', h):
                fn = m.group(1)
                if fn in ignore or fn in all_defined:
                    continue
                missing.add(fn)
        assert not missing, f"HTML 事件呼叫到未定義的函式：{sorted(missing)}"

    def test_js_internal_calls():
        # 檢查常見專案前綴的獨立函式呼叫是否皆有定義（可抓到如 renderStepsViewerHtml is not defined）
        # 先移除註解與純字串內容（保留模板字串 ${...} 內部）
        cleaned = re.sub(r"//.*", "", script)
        cleaned = re.sub(r"/\*[\s\S]*?\*/", "", cleaned)
        prefixes = (
            "render", "parse", "compile", "open", "toggle", "switch", "show",
            "hide", "update", "apply", "load", "save", "delete", "calc",
            "compute", "add", "remove", "reset", "clear", "copy", "sync",
            "handle", "setKitchen", "onKitchen", "onBread", "onOrder", "bindTouch"
        )
        builtins = {
            "parseFloat", "parseInt", "setTimeout", "setInterval", "clearTimeout",
            "clearInterval", "open", "alert", "confirm", "prompt", "showModal"
        }
        missing = set()
        for m in re.finditer(r'(?<![.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\s*\(', cleaned):
            fn = m.group(1)
            if fn in builtins or fn in all_defined:
                continue
            if fn.startswith(prefixes):
                missing.add(fn)
        assert not missing, f"JS 內呼叫到未定義的函式：{sorted(missing)}"

    def test_dom_ids_exist():
        html_body = html[: html.index("<script>")]
        html_ids = set(re.findall(r'\bid="([^"]+)"', html_body))
        # 收集模板中動態生成的靜態 id
        dynamic_ids = set(re.findall(r'\bid="([A-Za-z0-9_-]+)"', script))
        all_ids = html_ids | dynamic_ids
        # 找出純靜態 getElementById('xxx') 呼叫
        referenced = set(re.findall(r"getElementById\(\s*['\"]([A-Za-z0-9_-]+)['\"]\s*\)", script))
        # 允許舊版相容性保留（程式碼中皆有 null 防呆）的選填 ID
        compat_optional = {
            "tab-experiment-btn", "tab-experiment", "admin-purchase-section",
            "btnCancelPurchaseEdit", "order_unit_badge"
        }
        missing_ids = referenced - all_ids - compat_optional
        assert not missing_ids, f"JS 參照到 HTML 中不存在的元素 ID：{sorted(missing_ids)}"

    runner.test("HTML 所有 onclick/oninput/onchange 函式皆已定義", test_html_inline_handlers)
    runner.test("JS 內部所有功能函式呼叫皆已定義（防拼錯字）", test_js_internal_calls)
    runner.test("JS 靜態 getElementById 參照的 DOM ID 皆存在", test_dom_ids_exist)

    # ==========================================================
    # 3. 核心烘焙邏輯單元測試（直接執行 index.html 的真實函式）
    # ==========================================================
    print("\n[3/3] 核心烘焙商業邏輯 Unit Tests")

    def run_unit_suite():
        # 建立極簡瀏覽器 DOM Mock，直接載入 index.html 內的函式定義並進行測試
        # 抽取所有 function 宣告與純資料常數，避免載入時觸發 DOM 初始化事件
        harness = r"""
        const _mockElements = {};
        function makeMockEl(id, extra = {}) {
            const el = Object.assign({
                id: id || '',
                value: '',
                innerText: '',
                innerHTML: '',
                textContent: '',
                checked: true,
                disabled: false,
                style: {},
                dataset: {},
                children: [],
                classList: {
                    _s: new Set(),
                    add(c) { this._s.add(c); },
                    remove(c) { this._s.delete(c); },
                    contains(c) { return this._s.has(c); },
                    replace(a, b) { this._s.delete(a); this._s.add(b); },
                    toggle(c, force) {
                        if (force === undefined) { this._s.has(c) ? this._s.delete(c) : this._s.add(c); }
                        else if (force) this._s.add(c); else this._s.delete(c);
                    }
                },
                addEventListener() {},
                removeEventListener() {},
                appendChild(c) { this.children.push(c); return c; },
                querySelector() { return null; },
                querySelectorAll() { return []; },
                closest() { return null; },
                focus() {},
                reset() {},
                remove() {},
                setAttribute() {},
                removeAttribute() {},
                getAttribute() { return ''; },
                contains() { return false; },
                scrollIntoView() {}
            }, extra);
            if (id) _mockElements[id] = el;
            return el;
        }
        const document = {
            body: makeMockEl('body'),
            visibilityState: 'visible',
            getElementById(id) { return _mockElements[id] || makeMockEl(id); },
            querySelector(sel) {
                if (sel === 'input[name="bm_method"]:checked') return _mockElements['__bm_method_checked'] || { value: 'sponge' };
                return null;
            },
            querySelectorAll() { return []; },
            createElement(tag) { return makeMockEl('', { tagName: tag.toUpperCase() }); },
            addEventListener() {}
        };
        const window = {
            matchMedia() { return { matches: false }; },
            addEventListener() {},
            scrollTo() {},
            scrollBy() {},
            innerHeight: 800,
            navigator: {}
        };
        const navigator = {};
        const location = { protocol: 'http:', hostname: 'localhost' };
        const localStorage = { _m: {}, getItem(k) { return this._m[k] ?? null; }, setItem(k, v) { this._m[k] = String(v); }, removeItem(k) { delete this._m[k]; } };
        const sessionStorage = { _m: {}, getItem(k) { return this._m[k] ?? null; }, setItem(k, v) { this._m[k] = String(v); }, removeItem(k) { delete this._m[k]; } };
        const fetch = () => Promise.resolve({ json: () => Promise.resolve({}), text: () => Promise.resolve('{}') });
        const alert = () => {};
        const confirm = () => true;
        const prompt = () => '';
        const setTimeout = () => 0;
        const bootstrap = { Tab: { getOrCreateInstance: () => ({ show() {} }) }, Modal: { getOrCreateInstance: () => ({ show() {}, hide() {} }) }, Collapse: { getOrCreateInstance: () => ({ show() {}, hide() {} }) } };
        """

        tests_js = r"""
        function assert(cond, msg) {
            if (!cond) throw new Error('Assertion failed: ' + msg);
        }
        function assertEq(actual, expected, msg) {
            if (actual !== expected) {
                throw new Error((msg || '') + ' expected ' + JSON.stringify(expected) + ' but got ' + JSON.stringify(actual));
            }
        }

        // Test 1: 食譜名稱與版本解析
        const p1 = parseRecipeFullName('芋頭酥 - 減糖30%');
        assertEq(p1.mainName, '芋頭酥', 'parseRecipeFullName mainName');
        assertEq(p1.versionName, '減糖30%', 'parseRecipeFullName versionName');
        const p2 = parseRecipeFullName('生吐司');
        assertEq(p2.mainName, '生吐司', 'parseRecipeFullName default main');
        assertEq(p2.versionName, '經典原味', 'parseRecipeFullName default version');
        assertEq(buildRecipeFullName('生吐司', '經典原味'), '生吐司', 'buildRecipeFullName default');
        assertEq(buildRecipeFullName('生吐司', '70%中種法'), '生吐司 - 70%中種法', 'buildRecipeFullName versioned');

        // Test 2: 區塊標題與顆數/單顆克數解析
        const s1 = parseSectionTitleSpec('主麵團-12顆(60g/顆)');
        assertEq(s1.name, '主麵團', 'section name');
        assertEq(s1.count, '12', 'section count');
        assertEq(s1.gram, '60', 'section gram');
        assertEq(buildSectionTitle('主麵團', '12', '60'), '主麵團-12顆(60g/顆)', 'buildSectionTitle');

        // Test 3: 分階段步驟解析與閱讀檢視 HTML（含 XSS 跳脫）
        const stages = parseStepsText('## 油皮\n1. 揉成團\n2. 鬆弛30分\n## 烘烤\n1. 180/170度烤25分');
        assertEq(stages.length, 2, 'stages count');
        assertEq(stages[0].title, '油皮', 'stage 1 title');
        assertEq(stages[0].steps.length, 2, 'stage 1 steps');
        const readHtml = renderStepsReadViewHtml('## 測試\n1. <script>x</script>混合均勻', false);
        assert(readHtml.includes('&lt;script&gt;'), 'renderStepsReadViewHtml should escape HTML');
        assert(readHtml.includes('混合均勻'), 'renderStepsReadViewHtml should include step text');

        // Test 4: 純文字食譜匯入解析（多格式支援）
        _mockElements['import-recipe-text'] = makeMockEl('import-recipe-text', {
            value: [
                '蜂蜜生吐司（12顆）',
                '【材料】',
                'T55法國粉 250g（鳥越）',
                '160g 鮮奶',
                '細砂糖 25g、鹽 3g、速發酵母 3g',
                '無鹽奶油 30g (室溫軟化)',
                '【做法】',
                '1. 除奶油外全部打至擴展',
                '2. 加奶油打至薄膜，180/170度烤25分鐘'
            ].join('\n')
        });
        parseRecipeTextLocally();
        assert(lastParsedImportRecipe !== null, 'parseRecipeTextLocally should succeed');
        assertEq(lastParsedImportRecipe.main_name, '蜂蜜生吐司', 'imported main_name');
        assertEq(lastParsedImportRecipe.temp_up, '180', 'imported temp_up');
        assertEq(lastParsedImportRecipe.temp_down, '170', 'imported temp_down');
        assertEq(lastParsedImportRecipe.bake_time, '25', 'imported bake_time');
        assert(lastParsedImportRecipe.sections[0].items.length >= 6, 'should parse all 6 ingredients including T55, weight-first, and comma-separated');
        assertEq(lastParsedImportRecipe.steps[0].items.length, 2, 'should parse 2 steps');

        // Test 5: 麵包工法轉換（中種法、湯種法、液種法、直接法）+ 顆數×單顆克數合併縮放驗算
        bmUnifiedBase = {
            allItems: [
                { name: '高筋麵粉', weight: 300, brand: '', category: 'flour' },
                { name: '水', weight: 210, brand: '', category: 'water' },
                { name: '速發酵母', weight: 3, brand: '', category: 'yeast' },
                { name: '細砂糖', weight: 30, brand: '', category: 'other' },
                { name: '鹽', weight: 4.5, brand: '', category: 'other' },
                { name: '無鹽奶油', weight: 30, brand: '', category: 'other' }
            ],
            flours: [{ name: '高筋麵粉', weight: 300, brand: '', category: 'flour' }],
            waters: [{ name: '水', weight: 210, brand: '', category: 'water' }],
            milks: [],
            yeasts: [{ name: '速發酵母', weight: 3, brand: '', category: 'yeast' }],
            others: [
                { name: '細砂糖', weight: 30, brand: '', category: 'other' },
                { name: '鹽', weight: 4.5, brand: '', category: 'other' },
                { name: '無鹽奶油', weight: 30, brand: '', category: 'other' }
            ],
            preservedSections: [{ title: '芋頭內餡', count: '12', gram: '25', isPkg: false, items: [{ name: '芋泥', weight: 300, brand: '', pct: '' }] }],
            doughMeta: { count: '12', gram: '60' },
            totalFlour: 300, totalWater: 210, totalMilk: 0, totalLiquid: 210, totalYeast: 3, totalDoughWeight: 577.5
        };

        // 5a: 中種法（設定 12 顆 × 60g/顆 = 720g，中種＋主麵團合計必須等於 ~720g，且保留芋頭內餡）
        _mockElements['__bm_method_checked'] = { value: 'sponge' };
        _mockElements['bm_sponge_pct'] = makeMockEl('bm_sponge_pct', { value: '70' });
        _mockElements['bm_sponge_hyd'] = makeMockEl('bm_sponge_hyd', { value: '60' });
        _mockElements['bm_sponge_yeast'] = makeMockEl('bm_sponge_yeast', { value: '100' });
        _mockElements['bm_sponge_ferment'] = makeMockEl('bm_sponge_ferment', { value: 'cold' });
        _mockElements['bm_target_count'] = makeMockEl('bm_target_count', { value: '12' });
        _mockElements['bm_target_gram'] = makeMockEl('bm_target_gram', { value: '60' });
        const sp = computeBreadConversion();
        assertEq(sp.sections.length, 3, 'sponge should have 中種 + 主麵團 + preserved 芋頭內餡');
        assert(Math.abs(sp.combinedDoughTotal - 720) <= 1.0, 'sponge combined dough weight should scale to 12*60=720g, got ' + sp.combinedDoughTotal);
        assert(sp.sections[2].title.includes('芋頭內餡'), 'preserved section should remain intact');

        // 5b: 湯種法（1:5，不額外縮放時粉量守恆 300g）
        _mockElements['__bm_method_checked'] = { value: 'tangzhong' };
        _mockElements['bm_tz_pct'] = makeMockEl('bm_tz_pct', { value: '7' });
        _mockElements['bm_tz_ratio'] = makeMockEl('bm_tz_ratio', { value: '5' });
        _mockElements['bm_tz_extra_water'] = makeMockEl('bm_tz_extra_water', { value: '0' });
        _mockElements['bm_target_count'] = makeMockEl('bm_target_count', { value: '' });
        _mockElements['bm_target_gram'] = makeMockEl('bm_target_gram', { value: '' });
        const tz = computeBreadConversion();
        const tzFlourSum = tz.sections.slice(0, 2).flatMap(s => s.items).filter(i => i.name === '高筋麵粉').reduce((a, b) => a + b.weight, 0);
        assert(Math.abs(tzFlourSum - 300) < 0.2, 'tangzhong total flour should stay 300g, got ' + tzFlourSum);
        assert(Math.abs(tz.combinedDoughTotal - 577.5) < 0.2, 'tangzhong total dough weight should stay 577.5g, got ' + tz.combinedDoughTotal);

        // 5c: 液種法（30% 波蘭種，1:1 水合）
        _mockElements['__bm_method_checked'] = { value: 'poolish' };
        _mockElements['bm_poolish_pct'] = makeMockEl('bm_poolish_pct', { value: '30' });
        _mockElements['bm_poolish_yeast'] = makeMockEl('bm_poolish_yeast', { value: '0.2' });
        _mockElements['bm_poolish_ferment'] = makeMockEl('bm_poolish_ferment', { value: 'cold' });
        const pl = computeBreadConversion();
        const plFlour = pl.sections[0].items.find(i => i.name === '高筋麵粉').weight;
        const plWater = pl.sections[0].items.find(i => i.name === '水').weight;
        assertEq(plFlour, 90, '30% poolish flour should be 90g');
        assertEq(plWater, 90, '100% hydration poolish water should be 90g');

        print('UNIT_TESTS_PASSED');
        """

        rc, out, err = run_js(harness + "\n" + script + "\n" + tests_js)
        if rc != 0 or "UNIT_TESTS_PASSED" not in out:
            raise AssertionError(f"單元測試失敗：\nSTDOUT: {out}\nSTDERR: {err}")

    runner.test("食譜拆合、步驟解析與跳脫、純文字匯入、麵包工法轉換與顆數總重驗算", run_unit_suite)

    print(f"\n{'=' * 48}")
    if runner.failed == 0:
        print(f"🎉 全部測試通過！（{runner.passed}/{runner.passed}）")
        sys.exit(0)
    else:
        print(f"💥 測試失敗：{runner.failed} 項失敗，{runner.passed} 項通過")
        sys.exit(1)


if __name__ == "__main__":
    main()
