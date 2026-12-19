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
    title=page.get_by_title
    def scene(n):
        label('对比场景').select_option(str(n-1))
    def variant(n):
        label('场景条件').select_option(str(n))
    def send(text):
        label('出行需求').fill(text)
        label('发送消息').click()
        expect(label('发送消息')).to_be_visible(timeout=12000)

    for v in 'ABC':
        page.goto((root/f'dist/Compare-{v}.html').as_uri())
        loc('.cp'+v).wait_for()
        page.mouse.move(0,0)
        actual=page.screenshot(path=out/f'compare-{v}.png')
        if v=='C':
            assert actual==(root/'tests/baselines/compare-C.png').read_bytes()
        for i in range(1,8):
            scene(i)
            expect(loc(".chat")).to_have_count(1)
            for w,h in [(1280,720),(1920,1080),(1440,900)]:
                page.set_viewport_size({'width':w,'height':h})
                assert loc('.cpScroll').evaluate('e=>e.scrollWidth<=e.clientWidth'),(i,w,v)
            if i==1:
                expect(loc('.cpUse')).to_have_count(3)
                expect(loc('.cp')).to_contain_text('¥1124')
            if i==2:
                variant(1)
                expect(loc('.cpTime sup').first).to_have_text('+1')
            if i==3:
                expect(loc('.cpLeg')).to_have_count(12)
            if i==4:
                expect(loc('.cpScore').first).to_contain_text('综合得分')
                expect(loc('.cp')).to_contain_text('南京南')
            if i==5:
                expect(loc('.cpDock')).to_contain_text('¥1234')
                title('解锁此段').click()
                loc('.cpPick button').first.click()
            if i==6:
                expect(loc('.cpUse')).to_have_count(2)
                variant(1)
                expect(loc('.cpUse')).to_have_count(1)
            if i==7:
                expect(loc('.cpWarn')).to_contain_text('¥224')
                variant(1)
                expect(loc('.cpWarn')).to_contain_text('38 分钟')
                variant(2)
                expect(loc('.cpUse')).to_have_count(0)
                variant(3)
                expect(loc('.cpUse').first).to_be_disabled()
                loc('.cpWarn button').click()
                expect(loc('.cpUse').first).to_be_enabled()
    scene(1)
    label('出行需求').fill('草稿')
    title('展开对比').click()
    expect(loc('.chat')).to_be_hidden()
    title('恢复分栏').click()
    expect(label('出行需求')).to_have_value('草稿')
    loc('.cp .grip').press('ArrowLeft')
    expect(loc('.cp .grip')).to_have_attribute('aria-valuenow','66')
    send('我喜欢第一套方案的去程，但是第二套方案的返程更合适，帮我组合一下')
    loc('.cpTools button').first.click()
    expect(loc('.cpA .cpDock')).to_contain_text('¥1234')
    loc('.cpDock .primary').click()
    expect(loc('.prDock b')).to_have_text('¥1234')
    title('对比方案').click()
    send('选最便宜的那个，但是返程不要太晚')
    expect(loc('.chat')).to_contain_text('20:53')
    send('还是选择第二套吧')
    expect(loc('.prDock b')).to_have_text('¥1124')
    send('当前行程')
    expect(loc('.chat')).to_contain_text('模拟合计 ¥1124')
    send('重新对比')
    expect(loc('.cpUse')).to_have_count(3)
    loc('.cpUse').last.click()
    expect(loc('.prDock b')).to_have_text('¥1476')
    page.goto((root/'dist/Plan-2.html').as_uri())
    send('比较三套方案')
    expect(loc('.cpC')).to_be_visible()
    send('第一套去程和第二套返程组合')
    expect(loc('.cpDock')).to_be_visible()
    loc('.cpDock .primary').click()
    expect(loc('.planner')).to_be_visible()
    assert not errors,errors
    browser.close()
    print('comparison OK')
