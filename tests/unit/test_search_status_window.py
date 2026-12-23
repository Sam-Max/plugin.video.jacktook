from concurrent.futures import Future
from pathlib import Path
from unittest.mock import MagicMock, patch
from xml.etree import ElementTree

from lib.gui.search_status_window import SearchStatusWindow, SearchTask, SearchTaskManager


def search_status_xml():
    path = Path(__file__).resolve().parents[2] / "resources/skins/Default/1080i/search_status.xml"
    return ElementTree.parse(path).getroot()


def test_search_status_uses_dynamic_window_id_and_safe_controls():
    root = search_status_xml()
    assert "id" not in root.attrib
    for control in root.findall(".//control[@id]"):
        assert int(control.attrib["id"]) not in range(13000, 13100)
    assert root.find(".//control[@id='5001']").get("type") == "label"
    assert root.find(".//control[@id='5002']").get("type") == "progress"


def test_task_manager_snapshot_tasks_returns_copied_task_state():
    manager = SearchTaskManager(MagicMock())
    future = Future()
    task = SearchTask(
        name="Jackett",
        indexer_key="Jackett",
        status="Completed",
        result_count=3,
        error="",
        future=future,
    )
    manager.tasks.append(task)

    snapshots = manager.snapshot_tasks()
    snapshots[0].status = "Failed"

    assert snapshots[0].name == "Jackett"
    assert snapshots[0].result_count == 3
    assert manager.tasks[0].status == "Completed"


def test_search_status_window_on_init_does_not_start_background_gui_thread():
    manager = MagicMock()
    manager.snapshot_tasks.return_value = [
        SearchTask(name="Jackett", indexer_key="Jackett", status="Pending")
    ]
    window = SearchStatusWindow("search_status.xml", "/tmp", task_manager=manager)
    progress_control = MagicMock()
    label_control = MagicMock()

    def get_control(control_id):
        return label_control if control_id == 5001 else progress_control

    window.getControl = MagicMock(side_effect=get_control)
    window.setProperty = MagicMock()

    with patch("lib.gui.search_status_window.threading.Thread") as thread_mock:
        window.onInit()

    thread_mock.assert_not_called()
    window.getControl.assert_any_call(5001)
    label_control.setLabel.assert_called_once()
    window.setProperty.assert_any_call("task_0_name", "Jackett")


def test_search_status_window_poll_loop_closes_from_caller_thread_when_complete():
    manager = MagicMock()
    manager.is_complete = True
    manager.is_cancelled = False
    manager.snapshot_tasks.return_value = [
        SearchTask(name="Jackett", indexer_key="Jackett", status="Completed", result_count=2)
    ]
    window = SearchStatusWindow("search_status.xml", "/tmp", task_manager=manager)
    window.setProperty = MagicMock()
    progress_control = MagicMock()
    window.getControl = MagicMock(
        side_effect=lambda control_id: progress_control if control_id == 5002 else MagicMock()
    )
    window.close = MagicMock()

    with patch(
        "lib.gui.search_status_window.translation", side_effect=lambda label_id: f"t:{label_id}"
    ):
        window.run_until_complete(poll_interval_ms=0, final_delay_ms=0)

    window.setProperty.assert_any_call("task_0_status", "t:90246")
    window.setProperty.assert_any_call("search_results_count", "t:902432")
    progress_control.setPercent.assert_called_once_with(100)
    window.close.assert_called_once_with()


def test_search_status_window_cancel_button_cancels_pending_tasks():
    manager = MagicMock()
    window = SearchStatusWindow("search_status.xml", "/tmp", task_manager=manager)
    window.close = MagicMock()

    root = search_status_xml()
    button = root.find(".//control[@type='button'][label='$ADDON[plugin.video.jacktook 90242]']")
    assert button is not None
    assert root.findtext("defaultcontrol") == button.get("id") == "5004"
    window.onClick(int(button.attrib["id"]))

    manager.cancel_pending.assert_called_once_with()
    window.close.assert_called_once_with()
