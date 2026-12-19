from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parents[1]
out = root / 'test-results'
out.mkdir(exist_ok=True)
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel='msedge')
    page = browser.new_page(reduced_motion='reduce')
    page.set_default_timeout(4000)
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.context.set_offline(True)
    page.goto((root / 'dist/RailMind.html').as_uri(), wait_until='networkidle')
    page.mouse.move(0,0)
    sizes = [(1366,768),(1536,864),(1920,1080),(2560,1440),(1440,900)]
    for w, h in sizes:
        page.set_viewport_size({'width':w,'height':h})
        assert page.locator('body').evaluate('(b)=>b.scrollWidth<=innerWidth')
        assert page.locator('textarea').bounding_box()['y'] < h-80
    assert page.locator('.variants,.scenarioBar,.planTools').count()==0
    page.locator('.scenery img').evaluate('el=>el.decode()')
    # 连续调整视口后，等待线路图的合成层完成重绘。
    page.evaluate('document.fonts.ready')
    page.evaluate('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))')
    actual = page.screenshot(path=out/'home-1440x900.png')
    baseline = root/'tests/baselines/home-1440x900.png'
    assert actual==baseline.read_bytes(), '首页截图不一致，请对照 test-results 与 tests/baselines 检查差异'
    page.locator('.map').last.click()
    page.wait_for_selector('.actions')
    assert page.locator('.scenarioBar').count()==0
    page.screenshot(path=out/'plan.png')
    for w,h in sizes:
        page.set_viewport_size({'width':w,'height':h})
        assert page.locator('.prBody').evaluate('el=>el.scrollWidth<=el.clientWidth')
        assert page.locator('.composer').evaluate('el=>getComputedStyle(el).borderRadius==="20px"')
    page.locator('.prCover .viewCity').click()
    assert page.get_by_role('dialog').locator('h2').inner_text()=='上海 · 浦东夜景'
    page.keyboard.press('Escape')
    page.get_by_label('编辑条件').click()
    page.get_by_text('小周',exact=True).click()
    page.get_by_text('应用修改',exact=True).click()
    expect(page.locator('.prDock b')).to_have_text('¥2016')
    page.get_by_title('对比方案').click()
    expect(page.locator('.cpC .cpWarn')).to_contain_text('¥186')
    expect(page.locator('.cpTools')).to_have_count(0)
    page.get_by_title('返回行程').click()
    page.get_by_label('编辑条件').click()
    page.get_by_label('预算（元）').fill('2100')
    page.get_by_text('应用修改',exact=True).click()
    page.get_by_title('对比方案').click()
    page.locator('.cpC article').filter(has_text='经济优先').locator('.cpUse').click()
    expect(page.locator('.prDock b')).to_have_text('¥1686')
    page.locator('.prDock .prPrimary').click()
    page.set_viewport_size({'width':1366,'height':768})
    page.wait_for_selector('.actions')
    assert page.locator('.planner').is_visible()
    page.get_by_title('新建对话').click()
    page.locator('.historyRow').first.locator('.history').click()
    expect(page.locator('.prDock b')).to_have_text('¥1686')
    page.get_by_title('新建对话').click()
    page.get_by_label('出行需求').fill('学生票')
    page.keyboard.press('Enter')
    page.wait_for_selector('.source')
    page.get_by_title('搜索会话').click()
    page.get_by_placeholder('搜索最近对话').fill('南京')
    page.keyboard.press('Escape')
    for title in ['我的行程','订单中心','铁路知识','算法实验室']:
        page.get_by_title(title,exact=True).click()
        assert page.locator('header>b').inner_text()==title
        if title=='我的行程':
            grid = page.locator('.cityGrid')
            assert grid.locator('button').count()==12
            grid.evaluate('g=>Promise.all([...g.querySelectorAll("img")].map(i=>i.decode()))')
            grid.screenshot(path=out/'cities.png')
            for button in grid.locator('button').all():
                button.click()
                dialog=page.get_by_role('dialog')
                assert dialog.locator('h2').inner_text() in button.get_attribute('aria-label')
                assert dialog.locator('img').evaluate('i=>i.naturalWidth>=960')
                assert dialog.locator('a').first.get_attribute('href').startswith('https://commons.wikimedia.org/')
                assert dialog.locator('a').last.get_attribute('href').startswith('https://creativecommons.org/')
                page.keyboard.press('Escape')
    for scale in [1.25,1.5]:
        scaled=browser.new_page(viewport={'width':int(1920/scale),'height':int(1080/scale)},device_scale_factor=scale)
        scaled.context.set_offline(True)
        scaled.goto((root/'dist/RailMind.html').as_uri())
        assert scaled.locator('.home').evaluate('el=>el.scrollWidth<=el.clientWidth')
        scaled.close()
    pairs = ['武汉上海','北京西安','成都重庆','广州深圳','南京杭州','郑州长沙']
    page.set_viewport_size({'width':1440,'height':900})
    page.goto((root/'dist/RailMind.html').as_uri())
    page.locator('.suggestions button').first.click()
    assert page.locator('textarea').input_value()=='帮我规划一次周末旅行'
    page.get_by_title('语音听写演示').click()
    page.get_by_label('取消听写').click()
    assert page.locator('textarea').input_value()=='帮我规划一次周末旅行'
    page.locator('textarea').fill('')
    for i,pair in enumerate(pairs):
        page.get_by_label(pair[:2]+'至'+pair[2:],exact=True).click()
        photo=page.locator('.scenery img')
        assert photo.get_attribute('data-city')==pair[2:]
        photo.evaluate('el=>el.decode()')
        page.locator('.scenery').screenshot(path=out/('route-'+str(i)+'.png'))
        page.locator('.map').click()
        assert page.locator('.prHeading h2').inner_text().replace(' ','').replace('⇄','')==pair
        assert pair[2:] in page.locator('.question').inner_text()
        if i:
            page.locator('.prDock .prPrimary').click()
            page.get_by_title('我的行程').click()
            page.get_by_label('行程排序').select_option('1')
            page.locator('.trActions button:nth-child(2)').first.click()
            assert pair[2:] in page.locator('.prHeading h2').inner_text()
        page.get_by_title('新建对话').click()
    row=page.locator('.historyRow').first
    row.hover()
    row.locator('.more').click()
    page.get_by_text('重命名',exact=True).click()
    page.get_by_label('会话名称').fill('验收行程')
    page.get_by_text('确认重命名').click()
    page.get_by_text('验收行程',exact=True).hover()
    page.get_by_label('管理验收行程').click()
    page.get_by_text('删除',exact=True).click()
    page.get_by_text('确认删除').click()
    assert page.get_by_text('验收行程',exact=True).count()==0
    page.emulate_media(reduced_motion='no-preference')
    page.mouse.move(0,0)
    page.clock.install()
    page.goto((root/'dist/RailMind.html').as_uri())
    page.clock.fast_forward(8200)
    assert '西安' in page.locator('.stub').inner_text()
    page.locator('.map').hover()
    page.clock.fast_forward(8200)
    assert '西安' in page.locator('.stub').inner_text()
    page.get_by_label('播放轮播').click()
    page.locator('textarea').fill('草稿')
    page.clock.fast_forward(8200)
    assert '西安' in page.locator('.stub').inner_text()
    assert not errors,errors
    print('OK: offline, 12 photos, 5 sizes, 2 scales, approved homepage, 6 routes, planner, comparison, history, search')
    browser.close()
