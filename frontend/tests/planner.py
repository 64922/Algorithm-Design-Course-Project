from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root=Path(__file__).resolve().parents[1]
out=root/'test-results'
out.mkdir(exist_ok=True)
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel='msedge')
    page=browser.new_page(viewport={'width':1440,'height':900},reduced_motion='reduce')
    page.context.set_offline(True)
    page.set_default_timeout(4000)
    errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    loc=page.locator
    label=page.get_by_label
    title=page.get_by_title

    def select(n):
        label('规划场景').select_option(str(n-1))
        page.mouse.move(0,0)
        expect(loc('.chat')).to_have_count(1)

    def apply():
        page.get_by_text('应用修改',exact=True).click()
        loc('.prEditor').wait_for(state='hidden')

    def send(text):
        label('出行需求').fill(text)
        label('发送消息').click()
        expect(label('发送消息')).to_be_visible()

    page.goto((root/'dist/Plan-2.html').as_uri())
    loc('.planner').wait_for()
    loc('.prCover img').evaluate('i=>i.decode()')
    page.mouse.move(0,0)
    actual=loc('.planner').screenshot(path=out/'planner.png')
    assert actual==(root/'tests/baselines/planner-C.png').read_bytes()
    expect(loc('.prDock b')).to_have_text('¥1344')
    loc('.prCover .viewCity').click()
    label('关闭照片').click()
    for i in range(1,8):
        page.goto((root/f'dist/Plan-{i}.html').as_uri())
        expect(label('规划场景')).to_have_value(str(i-1))
        expect(loc('.planTools button')).to_have_count(1)
        expect(loc('.prSegment')).to_have_count([1,2,4,1,2,2,1][i-1])
        for w,h in [(1366,768),(1536,864),(1920,1080),(2560,1440),(1280,720),(1440,900)]:
            page.set_viewport_size({'width':w,'height':h})
            assert loc('.prBody').evaluate('e=>e.scrollWidth<=e.clientWidth'),(i,w)
            assert loc('.prDock').evaluate('e=>e.scrollWidth<=e.clientWidth && e.getBoundingClientRect().bottom<innerHeight')
        if i==3:
            loc('.prDest button').nth(1).click()
            expect(loc('.prCover img')).to_have_attribute('data-city','杭州')
            loc('.prTitle').first.click()
            expect(loc('.stubRail')).to_have_count(3)
        if i==4:
            expect(loc('.prLink')).to_contain_text('45 分钟')
            loc('.prRow button').first.click()
            expect(loc('.prChoice').nth(2)).to_be_disabled()
            expect(loc('.prChoice').nth(1)).to_be_enabled()
            label('关闭编辑').click()
        if i==5:
            label('编辑条件').click()
            label('返回日期').fill('2027-06-22')
            page.get_by_text('小周',exact=True).click()
            label('预算（元）').fill('2100')
            expect(loc('.prEstimate')).to_contain_text('2016')
            total=loc('.prDock b')
            expect(total).to_have_text('¥1344')
            apply()
            expect(total).to_have_text('¥2016')
            expect(loc('.prTitle').last).to_contain_text('6月22日')
        if i==6:
            expect(loc('.prAlert')).to_contain_text('没有可行组合')
        if i==7:
            expect(loc('.prTimes sup')).to_have_text('+1 天')
            loc('.prTimes button').first.click()
            expect(loc('.prStops')).to_contain_text('郑州东')
            loc('.prRow button').first.click()
            loc('.prChoice').nth(1).click()
            apply()
            expect(loc('.prDock b')).not_to_have_text('¥1030')
    select(2)
    send('帮我把人数改成三个人，预算提高到两千元，其他条件保持不变。')
    expect(loc('.prAlert')).to_contain_text('超出 ¥16')
    expect(loc('.prDock b')).to_have_text('¥2016')
    title('对比方案').click()
    expect(loc('.cpTools')).to_have_count(0)
    loc('.cpC article').filter(has_text='经济优先').locator('.cpUse').click()
    expect(loc('.prDock b')).to_have_text('¥1686')
    label('关闭画布').click()
    send('改成两个人')
    expect(loc('.prDock b')).to_have_text('¥1124')
    loc('.prDock .prPrimary').click()
    title('我的行程').click()
    label('行程排序').select_option('1')
    loc('.trActions button:nth-child(2)').first.click()
    expect(loc('.prDock b')).to_have_text('¥1124')
    send('按这个方案买往返车票')
    send('确认模拟购票')
    send('确认模拟购票')
    title('订单中心').click()
    expect(loc('.sxList button').filter(has_text='RM-P')).to_have_count(1)
    expect(loc('.sxHero')).to_contain_text('1124')
    assert not errors,errors
    print('OK: approved C, 7 scenes, 6 sizes, transfers, edits, dialogue, alternatives, saved plan')
    browser.close()
