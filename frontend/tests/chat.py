from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parents[1]
out = root / "test-results"
out.mkdir(exist_ok=True)
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge")
    page = browser.new_page(viewport={"width":1440,"height":900},reduced_motion="reduce")
    page.context.set_offline(True)
    page.set_default_timeout(5000)
    errors=[]
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    loc=page.locator
    label=page.get_by_label
    title=page.get_by_title

    def scene(n):
        page.goto((root/f"dist/Chat-{n}.html").as_uri())
        page.mouse.move(0,0)
        loc(".thread article").first.wait_for()
        assert label("体验场景").input_value()==str(n)
        assert not errors,errors

    def shot(n):
        actual=page.screenshot(path=out/f"chat-{n}.png")
        baseline=root/f"tests/baselines/chat/{n}.png"
        assert actual==baseline.read_bytes(), f"对话场景 {n} 与验收截图不同，请人工核对"

    def send(text):
        label("出行需求").fill(text)
        label("发送消息").click()
        expect(label("发送消息")).to_be_visible()

    scene(1)
    shot(1)
    label("发送消息").click()
    expect(loc(".reply table")).to_be_visible()
    expect(loc(".option")).to_have_count(3)
    send("第二个方案，改成三个人")
    expect(loc(".total")).to_contain_text("1686")
    title("有帮助",exact=True).last.click()
    assert title("有帮助",exact=True).last.get_attribute("aria-pressed")=="true"
    scene(2)
    loc(".progress button").click()
    expect(loc(".progress li")).to_have_count(4)
    page.wait_for_selector(".progress .done")
    assert not loc(".total").count()
    shot(2)
    expect(loc(".actions")).to_be_visible(timeout=9500)
    assert not loc(".progress ol").is_visible()
    expect(loc(".total")).to_contain_text("1344")
    title("重播场景").click()
    label("停止生成").click()
    page.wait_for_timeout(1400)
    assert not loc(".canvas").count()
    expect(loc(".halt")).to_be_visible()
    scene(3)
    label("增加人数").click()
    loc(".ref").first.hover()
    expect(loc("[role=tooltip]").first).to_be_visible()
    loc(".ref").first.click()
    page.mouse.move(0,0)
    expect(loc(".reader")).to_be_visible()
    shot(3)
    loc(".clause").last.click()
    page.keyboard.press("Escape")
    expect(loc(".total")).to_contain_text("2016")
    # 按渲染进度定格流式回答，避免机器速度影响截图时机。
    page.clock.install(time="2024-01-01T00:00:00Z")
    page.clock.pause_at("2024-01-01T00:00:10Z")
    scene(4)
    for _ in range(45):
        page.clock.run_for(66)
        if loc(".reply li:nth-child(2) li").count():
            break
    shot(4)
    page.clock.resume()
    label("停止生成").click()
    expect(loc(".halt")).to_be_visible()
    title("重新生成").click()
    expect(loc(".reply")).to_contain_text("这次")
    expect(loc(".reply table")).to_be_visible(timeout=18000)
    scroller=loc(".chat .scroll")
    scroller.evaluate("el=>el.scrollTop=0")
    expect(title("回到最新消息")).to_be_visible()
    page.wait_for_timeout(350)
    assert scroller.evaluate("el=>el.scrollTop")<10
    title("回到最新消息").click()
    expect(loc(".actions")).to_be_visible(timeout=12000)
    scene(5)
    shot(5)
    expect(loc(".total")).to_contain_text("2016")
    title("上一版本").click()
    expect(loc(".total")).to_contain_text("1344")
    send("第二个方案")
    loc(".question").first.hover()
    title("编辑提问").first.click()
    label("编辑提问",exact=True).fill("成都去重庆，三个人")
    page.get_by_text("保存并发送",exact=True).click()
    expect(loc(".actions")).to_be_visible()
    expect(loc(".canvas h2")).to_contain_text("重庆")
    title("上一版本").first.click()
    title("上一版本").first.click()
    expect(loc(".question")).to_have_count(2)
    expect(loc(".total")).to_contain_text("1124")
    scene(6)
    shot(6)
    label("出行需求").fill("保留这段草稿")
    loc(".fault button").click()
    expect(loc(".actions")).to_be_visible()
    assert label("出行需求").input_value()=="保留这段草稿"
    expect(loc(".canvas h2")).to_contain_text("重庆")
    for i in range(1,6):
        label("异常类型").select_option(str(i))
        expect(loc(".fault")).to_be_visible()
        loc(".fault button").click()
        if i==5:
            label("取消听写").click()
            assert label("出行需求").input_value()=="周末去重庆"
        else:
            expect(loc(".actions")).to_be_visible()
    for w,h in [(1366,768),(1536,864),(1920,1080),(2560,1440),(1280,720)]:
        page.set_viewport_size({"width":w,"height":h})
        for n in [1,3,5,6]:
            label("体验场景").select_option(str(n))
            if n==3:
                loc(".source").click()
            assert loc(".chat .scroll").evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert loc("header").evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert loc(".composer").bounding_box()['y']<h-75
    assert not errors,errors
    print("OK: 6 chat scenes, versions, reader, retry, scrolling, feedback, 5 viewports")
    browser.close()
