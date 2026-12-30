// Use a disposable payments lab. Each run replaces the in-memory snapshot.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
async function main(){
  const browser=await chromium.launch({channel:'chrome'})
  try{
    for(const width of [1280,375]){
      const page=await browser.newPage({viewport:{width,height:850}})
      page.setDefaultTimeout(7000)
      await page.goto('http://127.0.0.1:8765/')
      const result=page.locator('#result')
      await result.waitFor()
      for(const [fault,duration,expected] of [
        ['healthy',0,'0 of 180'],['inventory',10,'10 more failures'],
        ['inventory',3,'7 fewer failures'],['inventory',5,'2 more failures'],
        ['payments',5,'/search 5 → 0 · /pay 0 → 5'],
        ['payments',5,'Same failure count by route']
      ]){
        await page.selectOption('#fault',fault)
        assert.equal(await page.locator('#duration').isDisabled(),!duration)
        if(duration)await page.selectOption('#duration',String(duration))
        const pending=page.waitForResponse('**/api/experiment')
        await page.locator('#launch').press('Enter')
        const response=await pending
        assert.equal(response.status(),200)
        await result.waitFor()
        assert((await result.innerText()).includes(expected))
        if(expected.startsWith('Same'))assert(!(await result.innerText()).includes('→'))
        assert.equal((await response.json()).traces.filter(t=>t.spans[0].status>=500).length,duration)
        assert.equal(await page.locator('#headline').innerText(),duration?fault[0].toUpperCase()+fault.slice(1):'All clear')
        if(duration)assert((await page.locator('#comparison').innerText()).includes('Step '+(45+duration)))
        assert(await page.evaluate(()=>document.body.scrollWidth<=innerWidth))
      }
      await page.close()
    }
  }finally{await browser.close()}
}
main().catch(error=>{console.error(error);process.exitCode=1})
