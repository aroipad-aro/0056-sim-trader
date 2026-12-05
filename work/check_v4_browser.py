"""檢查桌機、手機版面、三方卡片與曲線，保存截圖。"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[1]
results=[]
with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    for name,width in [('desktop',1440),('mobile',390)]:
        page=browser.new_page(viewport={'width':width,'height':1000},device_scale_factor=1)
        errors=[]
        page.on('pageerror',lambda error:errors.append(str(error)))
        page.goto((ROOT/'index.html').as_uri(),wait_until='networkidle')
        page.wait_for_function('window.panelChartReady && window.chartReady',timeout=30000)
        assert page.locator('.advisor').count()==3
        assert page.locator('#panel-scores tr').count()==3
        assert page.locator('.advisor .latest[open]').count()==3
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        details=page.locator('.advisor details').first
        details.locator('summary').click()
        assert not details.evaluate('(e)=>e.open')
        details.locator('summary').click()
        page.get_by_text('GPT 原話 · 2026-12-05_gpt.md',exact=True).click()
        assert page.locator('pre.original').first.is_visible()
        page.get_by_text('GPT 原話 · 2026-12-05_gpt.md',exact=True).click()
        page.screenshot(path=str(ROOT/'work'/f'v4_{name}.png'),full_page=True)
        assert not errors,errors
        results.append(dict(viewport=width,errors=errors,cards=3,chart=True,horizontal_overflow=False))
        page.close()
    browser.close()
(ROOT/'work'/'v4_browser.json').write_text(json.dumps(results,ensure_ascii=False,indent=2)+'\n')
print(json.dumps(results,ensure_ascii=False))
