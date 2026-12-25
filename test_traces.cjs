// Run against python3 app.py --http-lab payments with Playwright and Chrome.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
async function main(){
  const browser = await chromium.launch({channel:'chrome'})
  try {
    for(const width of [1280,375]){
      const page = await browser.newPage({viewport:{width,height:850}})
      page.setDefaultTimeout(5000)
      await page.goto('http://127.0.0.1:8765/')
      const choice = page.locator('#traceChoice')
      await choice.waitFor()
      assert.equal(await page.locator('#time').innerText(),'Step 45')
      const payments=page.locator('.row').filter({hasText:/payments/i})
      assert.match(await payments.innerText(),/1 \/ 1/)
      await page.locator('#cursor').press('End')
      assert.match(await payments.innerText(),/0 \/ 1/)
      await payments.locator('.chart').click()
      assert.match(await page.locator('#time').innerText(),/Step (29|30)$/)
      assert.equal(await choice.locator('option').count(),5)
      await choice.selectOption('149')
      await page.locator('#hops').getByText('HTTP 503').waitFor()
      assert.match(await page.locator('#comparison').innerText(),/Step 50/)
      assert.equal(await page.locator('#hops small').count(),6)
      await choice.focus()
      await page.keyboard.press('Shift+Tab')
      assert.equal(await page.evaluate(()=>document.activeElement.id),'traceFilter')
      await page.selectOption('#traceFilter','all')
      assert.equal(await choice.locator('option').count(),180)
      assert.match(await choice.locator('option:checked').innerText(),/Step 49/)
      await choice.selectOption('135')
      assert.equal(await page.locator('#comparison').innerText(),'')
      assert.equal(await page.evaluate(()=>document.body.scrollWidth<=innerWidth),true)
      await page.selectOption('#scenario','healthy')
      await choice.waitFor({state:'hidden'})
      await page.selectOption('#scenario','local')
      await choice.waitFor()
      let release
      const pending = new Promise(resolve=>{release=resolve})
      await page.route('**/api/investigate', async route=>{
        await pending
        await route.fulfill({status:503,body:'Unavailable'})
      })
      await page.selectOption('#scenario','inventory')
      await page.getByText('Analyzing…').waitFor()
      assert(await choice.isHidden())
      release()
      await page.getByText(/Request failed/).waitFor()
      assert(await choice.isHidden())
      await page.close()
    }
  } finally { await browser.close() }
}
main().catch(error=>{console.error(error);process.exitCode=1})
