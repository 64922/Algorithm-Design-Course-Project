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
    def scene(n):
        label('行程场景').select_option(str(n-1))
        page.mouse.move(0,0)
    def capture(name):
        page.evaluate('Promise.all([...document.images].map(i=>i.decode()))')
        page.screenshot(path=out/f'trips-{name}.png')
    def send(q):
        label('出行需求').fill(q)
        label('发送消息').click()
        expect(label('发送消息')).to_be_visible(timeout=15000)
    for v in 'CBA':
        page.goto((root/f'dist/Trips-{v}.html').as_uri())
        loc('.tr'+v).wait_for()
        assert loc('.trTop').bounding_box()['height']<55
        capture(v)
        if v=='C': assert (out/'trips-C.png').read_bytes()==(root/'tests/baselines/trips-C.png').read_bytes()
        expect(loc('.trCard')).to_have_count(8 if v=='C' else 9)
        for n in range(1,9):
            scene(n)
            if n==5:
                button('关闭').click()
            if n==6:
                expect(loc('.planner')).to_be_visible()
                continue
            for w,h in [(1280,720),(1920,1080),(1440,900)]:
                page.set_viewport_size({'width':w,'height':h})
                assert loc('.trPage').evaluate('e=>e.scrollWidth<=e.clientWidth'),(n,w,v)
            if n==2:
                expect(loc('.trCard')).to_have_count(1 if v=='C' else 2)
            elif n==3:
                expect(loc('.prSegment')).to_have_count(4)
                if v=='C': capture('detail')
                loc('.prTimes button').first.click()
                expect(loc('.prStops')).to_be_visible()
            elif n==4:
                label('搜索行程').fill('不存在')
                button('清除筛选').click()
                label('行程排序').select_option('1')
                expect(loc('.trCard')).to_have_count(9)
            elif n==7:
                expect(loc('.trEmpty')).to_be_visible()
            elif n==8:
                if v=='C': capture('map')
                expect(loc('.trPath')).to_have_count(6)
                loc('.trJourneys button').first.click()
                expect(loc('.trPath').first).to_have_attribute('stroke','#ed7a20')
    scene(1)
    loc('.trTools button').nth(2).click()
    button('查看详情').click()
    button('RM-06001').click()
    expect(loc('.sxHero')).to_contain_text('RM-06001')
    scene(1)
    loc('.trTools button').first.click()
    loc('.trActions button:first-child').nth(0).click()
    loc('.trActions button:first-child').nth(1).click()
    button('开始对比').click()
    expect(loc('.trMetrics')).to_have_count(2)
    button('返回行程列表').click()
    scene(5)
    button('重命名').click()
    label('行程名称').fill('测试行程')
    button('保存名称').click()
    label('管理测试行程').click()
    button('复制行程').click()
    button('确认复制').click()
    expect(loc('.trCard')).to_have_count(10)
    label('管理测试行程').first.click()
    button('删除行程').click()
    button('确认删除').click()
    expect(loc('.trCard')).to_have_count(9)
    scene(6)
    send('在南京多停留一天，其他安排尽量保持不变')
    expect(loc('.prTitle').nth(1)).to_contain_text('7月6日')
    send('把这次旅行推迟一个星期')
    expect(loc('.prTitle').nth(0)).to_contain_text('7月11日')
    send('这次旅行增加一个人，重新帮我计算预算')
    expect(loc('.prDock b')).to_have_text('¥2154')
    loc('.prPrimary').click()
    button('另存为新计划').click()
    page.get_by_title('我的行程',exact=True).click()
    expect(loc('.trCard')).to_have_count(10)
    scene(6)
    send('行程推迟一天')
    loc('.prPrimary').click()
    button('更新原计划').click()
    page.get_by_title('我的行程',exact=True).click()
    expect(loc('.trCard')).to_have_count(9)
    expect(loc('.trCard').filter(has_text='江南三城漫游')).to_contain_text('2027.07.05')
    scene(7)
    button('开始规划').click()
    loc('.map').last.click()
    loc('.prPrimary').click(timeout=12000)
    page.get_by_title('我的行程',exact=True).click()
    expect(loc('.trCard')).to_have_count(1)
    expect(loc('.trCard')).to_contain_text('规划中')
    assert not errors,errors
    browser.close()
    print('Trips OK')
