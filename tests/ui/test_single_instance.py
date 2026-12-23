import uuid

from pdfeditor.ui.single_instance import InstanceServer, send_to_running


def test_second_launch_forwards_files(qtbot):
    name = f"pdfeditor-test-{uuid.uuid4().hex[:8]}"
    assert not send_to_running(["/x.pdf"], name)  # nobody listening: we're the first
    server = InstanceServer(name)
    assert server.listen()
    try:
        with qtbot.waitSignal(server.files_received, timeout=3000) as blocker:
            assert send_to_running(["/a b/one.pdf", "C:\\docs\\two.pdf"], name)
        assert blocker.args == [["/a b/one.pdf", "C:\\docs\\two.pdf"]]
        with qtbot.waitSignal(server.files_received, timeout=3000) as blocker:
            assert send_to_running([], name)  # plain relaunch just raises the window
        assert blocker.args == [[]]
    finally:
        server.close()


def test_window_opens_forwarded_files(window, pdf5):
    window.open_from_other_instance([str(pdf5)])
    assert window.current_tab().doc.path == pdf5.resolve()
