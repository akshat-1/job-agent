"""The assisted browser's generic autofill (any site), incl. LinkedIn-style hidden radios and typeaheads."""
import pathlib

from conftest import needs_browser

FORM = """<!doctype html><html><head>
<meta http-equiv="Content-Security-Policy" content="require-trusted-types-for 'script'"></head><body><form>
<label for=fn>First Name *</label><input id=fn>
<label>Last name <input name=ln></label>
<div><span>Email address</span><input type=email name=e></div>
<label for=cc>Phone country code</label><select id=cc><option>Select an option</option><option>India (+91)</option></select>
<label for=ph>Mobile phone number</label><input id=ph type=tel>
<label for=cv>Resume/CV</label><input id=cv type=file>
<label for=cl>Cover letter</label><input id=cl type=file>
<label for=sp>Do you require visa sponsorship?</label><select id=sp><option></option><option>Yes</option><option>No</option></select>
<fieldset><legend>Are you legally authorized to work in India?</legend>
 <input type=radio name=au id=auy style="opacity:0;position:absolute;width:1px;height:1px"><label for=auy>Yes</label>
 <input type=radio name=au id=aun style="opacity:0;position:absolute;width:1px;height:1px"><label for=aun>No</label></fieldset>
<label for=zip>ZIP / Postal Code</label><input id=zip>
<label for=why>Why do you want to work here?</label><textarea id=why></textarea>
</form></body></html>"""


@needs_browser
def test_generic_autofill(packet, tmp_path, monkeypatch):
    import assist
    from playwright.sync_api import sync_playwright
    page_file = tmp_path / "form.html"
    page_file.write_text(FORM, encoding="utf-8")
    monkeypatch.setattr(assist, "PROFILE_DIR", str(tmp_path / "browser-profile"))
    monkeypatch.setenv("CANDIDATE_PHONE", "")
    a = assist.Assistant(packet["pid"])
    url = pathlib.Path(page_file).as_uri()
    a.job = dict(a.job, apply_url=url, url=url, ats="other")
    with sync_playwright() as pw:
        ctx, page = a.open(pw, headless=True)
        try:
            assert page.evaluate("!!document.getElementById('__ja_host')"), "agent box not injected"
            page.evaluate("window.__jobAgent('fill')")
            a.pump(ctx, 500)
            v = page.evaluate("""() => ({fn: fn.value, ln: document.querySelector('[name=ln]').value,
                e: document.querySelector('[name=e]').value, cc: cc.value, sp: sp.value, auy: auy.checked,
                cv: cv.files.length, cl: cl.files.length, zip: zip.value, why: why.value})""")
        finally:
            ctx.close()
    assert v["fn"] == "Jordan" and v["ln"] == "Example" and v["e"] == "jordan.example@example.com"
    assert v["cc"] == "India (+91)" and v["sp"] == "No" and v["auy"] is True
    assert v["cv"] == 1 and v["cl"] == 0          # resume attached, cover-letter upload left alone
    assert v["zip"] == "560001" and v["why"] == ""  # essays are never written
