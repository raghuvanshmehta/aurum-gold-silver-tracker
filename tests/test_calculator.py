import os
import json
import pytest
import tempfile
import subprocess
from app import create_app
import database
from domestic_api import DomesticAPIClient
from tests.test_domestic import SAMPLE_DOMESTIC_RAW
from tests.test_api_routes import MOCK_RATES_PAYLOAD

@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)

# Shared Mock Data
DOMESTIC_RATES = {
    "gold": {
        "24K": {"per_gram": 12512.3},
        "22K": {"per_gram": 11461.3},
        "18K": {"per_gram": 9384.2}
    },
    "silver": {"per_gram": 152.94},
    "session": "AM",
    "date": "2026-11-30"
}

SPOT_RATES = {
    "gold": {
        "24K": {"per_gram": 7800.0},
        "22K": {"per_gram": 7150.0},
        "18K": {"per_gram": 5850.0}
    },
    "silver": {"per_gram": 96.0},
    "updated_at": "2026-11-30T10:00:00Z"
}

def _extract_calculator_js():
    """Extract the actual calculator JS functions from templates/index.html."""
    index_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates", "index.html")
    with open(index_path, "r", encoding="utf-8") as f:
        html = f.read()

    fmt_start = html.index("function formatINR(val)")
    fmt_end = html.index("// Understated Toast Notification", fmt_start)
    format_inr_js = html[fmt_start:fmt_end]

    calc_start = html.index("// Calculator Controls")
    calc_end = html.index("// Market Trends Controls & Real Historical Chart", calc_start)
    calc_js = html[calc_start:calc_end]

    return format_inr_js + "\n" + calc_js


def run_js_calculator(setup_code):
    """Executes the actual calculator JS from templates/index.html in Node.js with a mock DOM."""
    template = """
    const _elements = {};
    function _makeEl(id, initialValue = '') {
        const classes = new Set(id === 'calcSourceError' ? ['hidden'] : []);
        return {
            id,
            value: initialValue,
            textContent: '',
            className: '',
            classList: {
                add: (...cls) => cls.forEach(c => classes.add(c)),
                remove: (...cls) => cls.forEach(c => classes.delete(c)),
                contains: (c) => classes.has(c)
            }
        };
    }

    const _initialValues = {
        calcWeight: '10',
        calcMakingCharge: '10',
        calcGst: '3.0',
        summaryGstPercent: '3.0',
        summaryMakingType: '10%',
        summaryGstAmount: '₹ --'
    };
    const document = {
        getElementById(id) {
            if (!_elements[id]) {
                _elements[id] = _makeEl(id, _initialValues[id] || '');
                if (id === 'summaryGstPercent') _elements[id].textContent = '3.0';
                if (id === 'summaryMakingType') _elements[id].textContent = '10%';
                if (id === 'summaryGstAmount') _elements[id].textContent = '₹ --';
            }
            return _elements[id];
        }
    };

    let selectedCalcMetal = 'gold';
    let selectedCalcPurity = '22K';
    let makingType = 'percent';
    let currentRates = __SPOT_RATES__;
    let currentDomesticRates = __DOMESTIC_RATES__;

    __EXTRACTED_JS__

    function _parseINR(text) {
        if (!text || text === '₹ --' || text === 'Unavailable' || text === '--') return null;
        const cleaned = text.replace(/[^0-9.-]/g, '');
        const num = Number(cleaned);
        return Number.isFinite(num) ? num : null;
    }

    function _snapshotDOM() {
        const errBanner = document.getElementById('calcSourceError');
        return {
            summarySourceLabel: String(document.getElementById('summarySourceLabel').textContent),
            calcSourceMeta: String(document.getElementById('calcSourceMeta').textContent),
            summaryRatePerGram: String(document.getElementById('summaryRatePerGram').textContent),
            summaryWeight: String(document.getElementById('summaryWeight').textContent),
            summaryMakingType: String(document.getElementById('summaryMakingType').textContent),
            summaryBasePrice: String(document.getElementById('summaryBasePrice').textContent),
            summaryMakingAmount: String(document.getElementById('summaryMakingAmount').textContent),
            summarySubtotal: String(document.getElementById('summarySubtotal').textContent),
            summaryGstPercent: String(document.getElementById('summaryGstPercent').textContent),
            summaryGstAmount: String(document.getElementById('summaryGstAmount').textContent),
            summaryGrandTotal: String(document.getElementById('summaryGrandTotal').textContent),
            errorHidden: errBanner.classList.contains('hidden'),
            errorText: String(document.getElementById('calcSourceErrorText').textContent)
        };
    }

    function calculate(rawWeight, rawMaking, rawGst) {
        document.getElementById('calcWeight').value = rawWeight == null ? '' : String(rawWeight);
        document.getElementById('calcMakingCharge').value = rawMaking == null ? '' : String(rawMaking);
        document.getElementById('calcGst').value = rawGst == null ? '' : String(rawGst);

        calculateJewelleryCost();

        const dom = _snapshotDOM();
        const success = dom.errorHidden;
        return {
            success,
            error: success ? null : dom.errorText,
            source: selectedCalcSource,
            metal: selectedCalcMetal,
            purity: selectedCalcPurity,
            ratePerGram: _parseINR(dom.summaryRatePerGram),
            weight: Number(dom.summaryWeight) || null,
            baseMetalPrice: _parseINR(dom.summaryBasePrice),
            makingAmount: _parseINR(dom.summaryMakingAmount),
            subtotal: _parseINR(dom.summarySubtotal),
            gstAmount: _parseINR(dom.summaryGstAmount),
            grandTotal: _parseINR(dom.summaryGrandTotal),
            sourceMeta: dom.calcSourceMeta,
            dom
        };
    }

    __SETUP_CODE__
    """
    full_script = (
        template
        .replace("__SPOT_RATES__", json.dumps(SPOT_RATES))
        .replace("__DOMESTIC_RATES__", json.dumps(DOMESTIC_RATES))
        .replace("__EXTRACTED_JS__", _extract_calculator_js())
        .replace("__SETUP_CODE__", setup_code)
    )
    proc = subprocess.run(["node", "-e", full_script], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout.strip())

def test_calculator_ui_elements_and_labels(temp_db):
    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/")
        assert res.status_code == 200
        html = res.get_data(as_text=True)

        # Source selector buttons and meta/error displays
        assert 'id="calcSourceDomestic"' in html
        assert 'id="calcSourceSpot"' in html
        assert 'id="calcSourceMeta"' in html
        assert 'id="calcSourceError"' in html
        assert 'id="summarySourceLabel"' in html

        # Purity selector & configurable GST
        assert 'id="calcGst"' in html
        assert 'id="calcMakingCharge"' in html
        assert 'id="calcWeight"' in html

        # Default source and disclaimer
        assert "selectedCalcSource = 'domestic'" in html
        assert "Indian Domestic (IBJA)" in html
        assert "International Spot" in html
        assert "not a guaranteed quotation" in html
        assert "official hallmarking requires a BIS certification mark" in html
        assert "916 Fineness" in html

def test_silver_calculation_domestic_and_spot():
    """
    1. Select Domestic, Silver, 10g: uses domestic silver rate (₹152.94/g).
    2. Switch to Spot, Silver, 10g: uses spot silver rate (₹96.00/g).
    3. Verify changing gold purity grade has zero impact on silver rate.
    4. Check making charges and GST on silver.
    """
    js = """
    // 1. Domestic Silver 10g (10% making, 3% GST)
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'silver';
    const r1 = calculate(10, 10, 3);

    // Change gold purity while metal is silver - must have ZERO effect
    selectedCalcPurity = '18K';
    const r1_purity_test = calculate(10, 10, 3);

    // 2. International Spot Silver 10g (10% making, 3% GST)
    selectedCalcSource = 'spot';
    selectedCalcMetal = 'silver';
    const r2 = calculate(10, 10, 3);

    console.log(JSON.stringify({ r1, r1_purity_test, r2 }));
    """
    out = run_js_calculator(js)
    r1 = out["r1"]
    r1_test = out["r1_purity_test"]
    r2 = out["r2"]

    # Domestic silver verification
    assert r1["success"] is True
    assert r1["ratePerGram"] == 152.94
    assert r1["baseMetalPrice"] == 1529.4
    assert r1["makingAmount"] == 152.94
    assert r1["subtotal"] == 1682.34
    assert r1["gstAmount"] == 50.47
    assert r1["grandTotal"] == 1732.81

    # Gold purity change must not alter silver calculations
    assert r1_test["ratePerGram"] == r1["ratePerGram"]
    assert r1_test["grandTotal"] == r1["grandTotal"]

    # Spot silver verification
    assert r2["success"] is True
    assert r2["ratePerGram"] == 96.0
    assert r2["baseMetalPrice"] == 960.0
    assert r2["makingAmount"] == 96.0
    assert r2["subtotal"] == 1056.0
    assert r2["gstAmount"] == 31.68
    assert r2["grandTotal"] == 1087.68

def test_18k_gold_calculation_direct_rate():
    """
    1. Domestic Gold 18K, 10g: uses domestic 18K rate directly (9384.2).
    2. Spot Gold 18K, 10g: uses spot 18K rate directly (5850.0).
    3. Ensure no double-purification multiplier is applied.
    """
    js = """
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '18K';

    selectedCalcSource = 'domestic';
    const dom18k = calculate(10, 10, 3);

    selectedCalcSource = 'spot';
    const spot18k = calculate(10, 10, 3);

    console.log(JSON.stringify({ dom18k, spot18k }));
    """
    out = run_js_calculator(js)
    dom = out["dom18k"]
    spot = out["spot18k"]

    # Domestic 18K rate is 9384.2 per gram directly
    assert dom["ratePerGram"] == 9384.2
    assert dom["baseMetalPrice"] == 93842.0
    assert dom["makingAmount"] == 9384.2
    assert dom["subtotal"] == 103226.2
    assert dom["gstAmount"] == 3096.79
    assert dom["grandTotal"] == 106322.99
    # Confirm it was not scaled down by 18/24 (which would be 70381.5)
    assert dom["baseMetalPrice"] > 90000.0

    # Spot 18K rate is 5850.0 per gram directly
    assert spot["ratePerGram"] == 5850.0
    assert spot["baseMetalPrice"] == 58500.0
    assert spot["makingAmount"] == 5850.0
    assert spot["subtotal"] == 64350.0
    assert spot["gstAmount"] == 1930.5
    assert spot["grandTotal"] == 66280.5

def test_fixed_making_charges_scaling():
    """
    1. Gold 22K, 10g, fixed ₹100/g making charge:
       - expected making charges = ₹1,000.
       - subtotal = base metal value + ₹1,000.
       - GST calculated on subtotal.
    2. Repeat with 25g to ensure linear scaling (making = ₹2,500).
    """
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';
    makingType = 'fixed';

    const r10g = calculate(10, 100, 3);
    const r25g = calculate(25, 100, 3);

    console.log(JSON.stringify({ r10g, r25g }));
    """
    out = run_js_calculator(js)
    r10g = out["r10g"]
    r25g = out["r25g"]

    # 10g: Base = 11461.3 * 10 = 114613.0, Making = 10 * 100 = 1000.0
    assert r10g["baseMetalPrice"] == 114613.0
    assert r10g["makingAmount"] == 1000.0
    assert r10g["subtotal"] == 115613.0
    assert r10g["gstAmount"] == 3468.39
    assert r10g["grandTotal"] == 119081.39

    # 25g: Base = 11461.3 * 25 = 286532.5, Making = 25 * 100 = 2500.0
    assert r25g["baseMetalPrice"] == 286532.5
    assert r25g["makingAmount"] == 2500.0
    assert r25g["subtotal"] == 289032.5
    assert r25g["gstAmount"] == 8670.98
    assert r25g["grandTotal"] == 297703.48

def test_source_switching_and_unavailable_data_isolation():
    """
    1. Switch between Domestic and Spot multiple times.
    2. Domestic data unavailable while Spot is available: shows error, NO fallback to Spot.
    3. Spot data unavailable while Domestic is available: shows error, NO fallback to Domestic.
    4. Switching back restores the calculation cleanly.
    """
    js = """
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';

    // Step 1: Initial Domestic
    selectedCalcSource = 'domestic';
    const s1 = calculate(10, 10, 3);

    // Step 2: Switch to Spot
    selectedCalcSource = 'spot';
    const s2 = calculate(10, 10, 3);

    // Step 3: Switch back to Domestic
    selectedCalcSource = 'domestic';
    const s3 = calculate(10, 10, 3);

    // Step 4: Simulate Domestic Unavailable while Spot is available
    currentDomesticRates = null;
    selectedCalcSource = 'domestic';
    const domUnavailable = calculate(10, 10, 3);

    // Step 5: Switch to Spot when Domestic is unavailable -> Spot works
    selectedCalcSource = 'spot';
    const spotWorks = calculate(10, 10, 3);

    // Step 6: Simulate Spot Unavailable while Domestic is restored
    currentDomesticRates = {
        gold: { '22K': { per_gram: 11461.3 } },
        silver: { per_gram: 152.94 },
        session: 'AM',
        date: '2026-11-30'
    };
    currentRates = null;
    selectedCalcSource = 'spot';
    const spotUnavailable = calculate(10, 10, 3);

    // Step 7: Switch back to Domestic -> Domestic works
    selectedCalcSource = 'domestic';
    const domRestored = calculate(10, 10, 3);

    console.log(JSON.stringify({
        s1, s2, s3, domUnavailable, spotWorks, spotUnavailable, domRestored
    }));
    """
    out = run_js_calculator(js)

    # Initial toggles
    assert out["s1"]["source"] == "domestic"
    assert out["s1"]["ratePerGram"] == 11461.3
    assert out["s2"]["source"] == "spot"
    assert out["s2"]["ratePerGram"] == 7150.0
    assert out["s3"]["source"] == "domestic"
    assert out["s3"]["ratePerGram"] == 11461.3

    # Error isolation: Domestic unavailable -> does NOT fall back to spot 7150.0
    assert out["domUnavailable"]["success"] is False
    assert "Domestic benchmark rates unavailable" in out["domUnavailable"]["error"]
    assert out["domUnavailable"]["ratePerGram"] is None
    assert out["domUnavailable"]["grandTotal"] is None

    # Spot still works independently
    assert out["spotWorks"]["success"] is True
    assert out["spotWorks"]["ratePerGram"] == 7150.0

    # Error isolation: Spot unavailable -> does NOT fall back to domestic 11461.3
    assert out["spotUnavailable"]["success"] is False
    assert "International spot rates unavailable" in out["spotUnavailable"]["error"]
    assert out["spotUnavailable"]["ratePerGram"] is None
    assert out["spotUnavailable"]["grandTotal"] is None

    # Restoring domestic works
    assert out["domRestored"]["success"] is True
    assert out["domRestored"]["ratePerGram"] == 11461.3

def test_input_validation_edge_cases():
    """
    Test edge cases:
    - Zero weight
    - Negative weight
    - Empty weight
    - Invalid/negative making charges
    - Percentage making charges > 100%
    - Negative GST
    - GST > 100%
    - Very large weight
    - Very large making charges
    Ensures no NaN, Infinity, or negative totals.
    """
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';

    const zeroWeight = calculate(0, 10, 3);
    const negWeight = calculate(-5, 10, 3);
    const emptyWeight = calculate('', 10, 3);
    const negMaking = calculate(10, -20, 3);

    makingType = 'percent';
    const overMakingPct = calculate(10, 150, 3);

    const negGst = calculate(10, 10, -5);
    const overGst = calculate(10, 10, 105);

    const hugeWeight = calculate(10000000, 10, 3);

    makingType = 'fixed';
    const hugeFixedMaking = calculate(10, 9999999, 3);

    console.log(JSON.stringify({
        zeroWeight, negWeight, emptyWeight, negMaking, overMakingPct,
        negGst, overGst, hugeWeight, hugeFixedMaking
    }));
    """
    out = run_js_calculator(js)

    for case_name, res in out.items():
        # Every invalid input must return success: false with an error message
        assert res["success"] is False, f"Expected failure on {case_name}"
        assert res["error"] is not None
        assert res["grandTotal"] is None, f"Expected grandTotal=None on {case_name}"
        assert res["baseMetalPrice"] is None
        assert res["gstAmount"] is None, f"Expected gstAmount=None on {case_name}"


def _assert_all_outputs_cleared(res, label):
    """Verify every monetary output and breakdown label is reset when invalid/unavailable."""
    assert res["success"] is False, f"Expected failure for {label}"
    assert res["error"], f"Expected non-empty error for {label}"
    dom = res["dom"]
    assert dom["summaryBasePrice"] == "₹ --", f"{label}: stale base price {dom['summaryBasePrice']}"
    assert dom["summaryMakingAmount"] == "₹ --", f"{label}: stale making amount {dom['summaryMakingAmount']}"
    assert dom["summarySubtotal"] == "₹ --", f"{label}: stale subtotal {dom['summarySubtotal']}"
    assert dom["summaryGstAmount"] == "₹ --", f"{label}: stale GST amount {dom['summaryGstAmount']}"
    assert dom["summaryGrandTotal"] == "₹ --", f"{label}: stale grand total {dom['summaryGrandTotal']}"
    assert dom["summaryGstPercent"] == "--", f"{label}: stale GST % label {dom['summaryGstPercent']}"
    assert dom["summaryMakingType"] == "--", f"{label}: stale making label {dom['summaryMakingType']}"
    assert dom["summaryWeight"] == "--", f"{label}: stale weight label {dom['summaryWeight']}"


def test_invalid_weight_clears_all_outputs_including_gst():
    """Valid calculation followed by invalid weight must clear all monetary fields including GST."""
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';
    makingType = 'percent';

    const validBefore = calculate(10, 10, 3);
    const zero = calculate(0, 10, 3);

    calculate(10000, 10, 3);
    const overMax = calculate(100001, 10, 3);

    calculate(10, 10, 3);
    const negative = calculate(-5, 10, 3);

    calculate(10, 10, 3);
    const empty = calculate('', 10, 3);

    calculate(10, 10, 3);
    const nonNumeric = calculate('abc', 10, 3);

    calculate(10, 10, 3);
    const partialNumeric = calculate('12abc', 10, 3);

    calculate(10, 10, 3);
    const infinityStr = calculate('Infinity', 10, 3);

    console.log(JSON.stringify({ validBefore, zero, overMax, negative, empty, nonNumeric, partialNumeric, infinityStr }));
    """
    out = run_js_calculator(js)
    assert out["validBefore"]["success"] is True
    assert out["validBefore"]["gstAmount"] > 0

    for name in ["zero", "overMax", "negative", "empty", "nonNumeric", "partialNumeric", "infinityStr"]:
        _assert_all_outputs_cleared(out[name], f"weight={name}")


def test_invalid_gst_clears_all_outputs_and_label():
    """Invalid GST must clear all monetary outputs and never leave a stale or misleading GST % label."""
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';
    makingType = 'percent';

    const valid15 = calculate(10, 10, 15);
    const over100 = calculate(10, 10, 150);

    calculate(10, 10, 3);
    const negative = calculate(10, 10, -1);

    calculate(10, 10, 3);
    const empty = calculate(10, 10, '');

    calculate(10, 10, 3);
    const nonNumeric = calculate(10, 10, 'abc');

    calculate(10, 10, 3);
    const partialNumeric = calculate(10, 10, '12abc');

    const zeroBoundary = calculate(10, 10, 0);
    const maxBoundary = calculate(10, 10, 100);

    console.log(JSON.stringify({ valid15, over100, negative, empty, nonNumeric, partialNumeric, zeroBoundary, maxBoundary }));
    """
    out = run_js_calculator(js)
    assert out["valid15"]["success"] is True
    assert out["valid15"]["dom"]["summaryGstPercent"] == "15"

    for name in ["over100", "negative", "empty", "nonNumeric", "partialNumeric"]:
        _assert_all_outputs_cleared(out[name], f"gst={name}")
        assert out[name]["dom"]["summaryGstPercent"] == "--"

    assert out["zeroBoundary"]["success"] is True
    assert out["zeroBoundary"]["gstAmount"] == 0.0
    assert out["zeroBoundary"]["dom"]["summaryGstPercent"] == "0"

    assert out["maxBoundary"]["success"] is True
    assert out["maxBoundary"]["gstAmount"] == out["maxBoundary"]["subtotal"]
    assert out["maxBoundary"]["dom"]["summaryGstPercent"] == "100"


def test_invalid_making_charges_clears_all_outputs():
    """Invalid percent or fixed making charges must clear all monetary outputs including GST."""
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';

    makingType = 'percent';
    calculate(10, 10, 3);
    const pctNegative = calculate(10, -1, 3);

    calculate(10, 10, 3);
    const pctOver100 = calculate(10, 100.01, 3);

    calculate(10, 10, 3);
    const pctEmpty = calculate(10, '', 3);

    calculate(10, 10, 3);
    const pctPartial = calculate(10, '12abc', 3);

    const pctZeroValid = calculate(10, 0, 3);
    const pctMaxValid = calculate(10, 100, 3);

    makingType = 'fixed';
    calculate(10, 100, 3);
    const fixedNegative = calculate(10, -1, 3);

    calculate(10, 100, 3);
    const fixedOverMax = calculate(10, 100000.01, 3);

    calculate(10, 100, 3);
    const fixedEmpty = calculate(10, '', 3);

    calculate(10, 100, 3);
    const fixedNonNumeric = calculate(10, 'xyz', 3);

    const fixedZeroValid = calculate(10, 0, 3);
    const fixedMaxValid = calculate(10, 100000, 3);

    console.log(JSON.stringify({
        pctNegative, pctOver100, pctEmpty, pctPartial, pctZeroValid, pctMaxValid,
        fixedNegative, fixedOverMax, fixedEmpty, fixedNonNumeric, fixedZeroValid, fixedMaxValid
    }));
    """
    out = run_js_calculator(js)
    for name in ["pctNegative", "pctOver100", "pctEmpty", "pctPartial", "fixedNegative", "fixedOverMax", "fixedEmpty", "fixedNonNumeric"]:
        _assert_all_outputs_cleared(out[name], f"making={name}")

    for valid_name in ["pctZeroValid", "pctMaxValid", "fixedZeroValid", "fixedMaxValid"]:
        assert out[valid_name]["success"] is True


def test_strict_numeric_parsing_rejects_partial_and_malformed_inputs():
    """parseStrictNumber must reject 12abc, hex, scientific notation, commas, and malformed numbers."""
    js = """
    selectedCalcSource = 'domestic';
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';
    makingType = 'percent';

    const wPartial = calculate('12abc', 10, 3);
    const mPartial = calculate(10, '12abc', 3);
    const gPartial = calculate(10, 10, '12abc');
    const wHex = calculate('0x10', 10, 3);
    const wComma = calculate('1,000', 10, 3);
    const wSci = calculate('1e2', 10, 3);
    const wTrailingDot = calculate('10.', 10, 3);
    const wDoubleMinus = calculate('--5', 10, 3);

    const validDecimal = calculate('11.6638', '12.5', '3.0');
    const validLeadingDot = calculate('.5', '.5', '.5');

    console.log(JSON.stringify({
        wPartial, mPartial, gPartial, wHex, wComma, wSci, wTrailingDot, wDoubleMinus,
        validDecimal, validLeadingDot
    }));
    """
    out = run_js_calculator(js)
    for bad in ["wPartial", "mPartial", "gPartial", "wHex", "wComma", "wSci", "wTrailingDot", "wDoubleMinus"]:
        _assert_all_outputs_cleared(out[bad], f"strict={bad}")

    assert out["validDecimal"]["success"] is True
    assert out["validDecimal"]["weight"] == 11.6638
    assert out["validLeadingDot"]["success"] is True
    assert out["validLeadingDot"]["weight"] == 0.5


def test_unavailable_source_scenarios_clear_all_outputs_and_restore():
    """Unavailable selected source clears all values including GST, never falls back, and restores cleanly."""
    js = """
    selectedCalcMetal = 'gold';
    selectedCalcPurity = '22K';
    makingType = 'percent';

    // Populate valid domestic calculation first
    selectedCalcSource = 'domestic';
    const initialValid = calculate(10, 10, 3);

    // 1. Domestic unavailable, Spot available
    currentDomesticRates = null;
    selectedCalcSource = 'domestic';
    const domMissing = calculate(10, 10, 3);

    // Switch to available Spot
    selectedCalcSource = 'spot';
    const spotWorks = calculate(10, 10, 3);

    // 2. Spot unavailable, Domestic available
    currentDomesticRates = {
        gold: { '24K': { per_gram: 12512.3 }, '22K': { per_gram: 11461.3 }, '18K': { per_gram: 9384.2 } },
        silver: { per_gram: 152.94 },
        session: 'AM',
        date: '2026-11-30'
    };
    currentRates = null;
    selectedCalcSource = 'spot';
    const spotMissing = calculate(10, 10, 3);

    // Switch back to available Domestic
    selectedCalcSource = 'domestic';
    const domRestored = calculate(10, 10, 3);

    // 3. Both unavailable
    currentDomesticRates = null;
    currentRates = null;
    selectedCalcSource = 'domestic';
    const bothMissingDom = calculate(10, 10, 3);
    selectedCalcSource = 'spot';
    const bothMissingSpot = calculate(10, 10, 3);

    console.log(JSON.stringify({
        initialValid, domMissing, spotWorks, spotMissing, domRestored, bothMissingDom, bothMissingSpot
    }));
    """
    out = run_js_calculator(js)
    assert out["initialValid"]["success"] is True
    assert out["initialValid"]["gstAmount"] > 0

    for name in ["domMissing", "spotMissing", "bothMissingDom", "bothMissingSpot"]:
        _assert_all_outputs_cleared(out[name], name)
        assert out[name]["dom"]["summaryRatePerGram"] == "Unavailable"

    assert out["spotWorks"]["success"] is True
    assert out["spotWorks"]["ratePerGram"] == 7150.0
    assert out["domRestored"]["success"] is True
    assert out["domRestored"]["ratePerGram"] == 11461.3


def test_verified_calculation_scenarios_preserved():
    """Verify Domestic 24K/22K 10g and Spot 22K 25g remain exact to two decimals."""
    js = """
    selectedCalcMetal = 'gold';
    makingType = 'percent';

    selectedCalcSource = 'domestic';
    selectedCalcPurity = '24K';
    const dom24k = calculate(10, 10, 3);

    selectedCalcPurity = '22K';
    const dom22k = calculate(10, 10, 3);

    selectedCalcSource = 'spot';
    selectedCalcPurity = '22K';
    const spot22k25g = calculate(25, 10, 3);

    console.log(JSON.stringify({ dom24k, dom22k, spot22k25g }));
    """
    out = run_js_calculator(js)

    # Domestic 24K 10g: 12512.3 * 10 = 125123.0; +10% = 137635.3; +3% GST (4129.06) = 141764.36
    assert out["dom24k"]["baseMetalPrice"] == 125123.0
    assert out["dom24k"]["makingAmount"] == 12512.3
    assert out["dom24k"]["subtotal"] == 137635.3
    assert out["dom24k"]["gstAmount"] == 4129.06
    assert out["dom24k"]["grandTotal"] == 141764.36

    # Domestic 22K 10g: 11461.3 * 10 = 114613.0; +10% = 126074.3; +3% GST (3782.23) = 129856.53
    assert out["dom22k"]["baseMetalPrice"] == 114613.0
    assert out["dom22k"]["makingAmount"] == 11461.3
    assert out["dom22k"]["subtotal"] == 126074.3
    assert out["dom22k"]["gstAmount"] == 3782.23
    assert out["dom22k"]["grandTotal"] == 129856.53

    # Spot 22K 25g: 7150 * 25 = 178750.0; +10% (17875) = 196625.0; +3% GST (5898.75) = 202523.75
    assert out["spot22k25g"]["baseMetalPrice"] == 178750.0
    assert out["spot22k25g"]["makingAmount"] == 17875.0
    assert out["spot22k25g"]["subtotal"] == 196625.0
    assert out["spot22k25g"]["gstAmount"] == 5898.75
    assert out["spot22k25g"]["grandTotal"] == 202523.75
