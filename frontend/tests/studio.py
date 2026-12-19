from base64 import b64encode
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root=Path(__file__).resolve().parents[1]
out=root/'test-results'
out.mkdir(exist_ok=True)
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel='msedge')
    page=browser.new_page(viewport={'width':1440,'height':900},reduced_motion='reduce')
    page.context.set_offline(True)
    page.set_default_timeout(4500)
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    loc=page.locator
    label=page.get_by_label
    def button(text):
        return page.get_by_role('button',name=text,exact=True).first

    for i in [2,3,4]:
        page.goto((root/f'dist/Studio-{i}.html').as_uri())
        loc('.sx').wait_for()
        for w,h in [(1280,720),(1920,1080),(1440,900)]:
            page.set_viewport_size({'width':w,'height':h})
            assert loc('.sx').evaluate('e=>e.scrollWidth<=e.clientWidth')
        page.evaluate('Promise.all([...document.images].map(i=>i.decode()))')
        page.evaluate('document.fonts.ready')
        page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))')
        actual=page.screenshot(path=out/f'studio-{i}.png')
        baseline=(root/f'tests/baselines/studio-{i}.png').read_bytes()
        # Edge 渐变与圆角合成存在微小色差，保留验收图，检查像素偏差和明显变化。
        if actual!=baseline:
            delta=page.evaluate("""async sources=>{
                const [a,b]=await Promise.all(sources.map(async src=>{
                    const img=new Image()
                    img.src='data:image/png;base64,'+src
                    await img.decode()
                    const ctx=new OffscreenCanvas(img.width,img.height).getContext('2d')
                    ctx.drawImage(img,0,0)
                    return ctx.getImageData(0,0,img.width,img.height).data
                }))
                let sum=0,large=0
                for(let j=0;j<a.length;j++){
                    const d=Math.abs(a[j]-b[j])
                    sum+=d
                    if(d>20)large++
                }
                return [sum/(a.length*.75),large]
            }""",[b64encode(data).decode() for data in (baseline,actual)])
            assert delta[0]<0.25 and delta[1]<30,(i,delta)
    page.goto((root/'dist/RailMind.html').as_uri())
    expect(loc('.planTools')).to_have_count(0)
    page.get_by_title('算法实验室',exact=True).click()
    expect(loc('.sxMarked')).to_contain_text('武汉')
    button('对话追踪').click()
    expect(loc('.sxFlow button')).to_have_count(6)
    button('检索分析').click()
    button('宠物托运').click()
    expect(loc('.sx')).to_contain_text('缺少适用证据')
    button('模型评估').click()
    expect(loc('tbody tr')).to_have_count(4)
    button('行程搜索').click()
    expect(loc('tbody tr')).to_have_count(3)
    page.get_by_title('铁路知识',exact=True).click()
    label('铁路提问').fill('学生票核验')
    button('提问').click()
    expect(loc('.sxRead')).to_contain_text('学生优惠')
    label('铁路提问').fill('外星旅行')
    button('提问').click()
    expect(loc('.sx')).to_contain_text('未找到')
    page.get_by_title('订单中心',exact=True).click()
    button('改签').click()
    label('确认操作').fill('确认退票')
    button('发送').click()
    expect(loc('.sxDetail')).to_contain_text('未办理')
    label('确认操作').fill('确认改签')
    button('发送').click()
    expect(loc('.sxTicket').first).to_contain_text('已改签')
    button('退票').click()
    label('确认操作').fill('确认退票')
    button('发送').click()
    expect(loc('.sxTicket').first).to_contain_text('已退票')
    expect(loc('.sxTicket').nth(1)).to_contain_text('已出票')
    page.get_by_title('我的行程',exact=True).click()
    button('查看详情').click()
    button('RM-06001').click()
    expect(loc('.sxTicket').first).to_contain_text('已退票')
    assert not errors,errors
    print('studio OK')
    browser.close()
