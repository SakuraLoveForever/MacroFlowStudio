"""Static task eligibility tests; no network or client execution."""
import unittest

from macroflow.execution.adventure_tasks import completed_adventure_tasks


def task(task_id=1, value=3, target=3, task_type=1, **extra):
    return {"taskInfo": {"id": task_id, "name": f"任务{task_id}",
                         "targetValue": target, "taskType": task_type, **extra},
            "value": value}


class AdventureTaskRewardsTests(unittest.TestCase):
    def test_progress_completed_ids_type_filters_and_deduplication(self):
        info = {"rpgTaskProgressMap": {
            "first": task(1), "duplicate": task(1), "claimed": task(2),
            "unfinished": task(3, value=2),
            "type2": task(4, task_type=2), "type3": task(5, task_type=3),
            "type4": task(6, task_type=4), "zero": task(7, value=0, target=0),
            "fraction": task(8, value=3.5, target=3.25),
            "weekly": task(9, task_type=19),
            "weekly_chest": task(10, task_type=19, type=305),
        }, "completedTaskSet": [2]}
        self.assertEqual(completed_adventure_tasks(info), [
            {"id": 1, "name": "任务1"}, {"id": 7, "name": "任务7"},
            {"id": 8, "name": "任务8"},
        ])

    def test_malformed_and_nonfinite_values_never_create_claims(self):
        bad = [None, {}, {"value": 3}, {"taskInfo": None, "value": 3}]
        bad += [task(task_id=value) for value in (True, 0, -1, "1", 1.5)]
        bad += [task(value=value) for value in (True, None, "3", float("nan"), float("inf"))]
        bad += [task(target=value) for value in (False, None, "3", -1, float("nan"), float("inf"))]
        bad += [task(task_type=value) for value in (True, None, "1")]
        missing_target = task()
        del missing_target["taskInfo"]["targetValue"]
        bad.append(missing_target)
        missing_value = task()
        del missing_value["value"]
        bad.append(missing_value)
        for row in bad:
            with self.subTest(row=row), self.assertRaises(ValueError):
                completed_adventure_tasks({"rpgTaskProgressMap": {"bad": row}})

    def test_absent_or_invalid_map_is_empty(self):
        for info in ({}, {"rpgTaskProgressMap": None}, {"rpgTaskProgressMap": []}):
            self.assertEqual(completed_adventure_tasks(info), [])

    def test_unverified_wire_times_do_not_filter_finished_tasks(self):
        info = {"rpgTaskProgressMap": {"1": task(startTime=9999999999999, endTime=1)},
                "completedTaskSet": [True]}
        self.assertEqual(completed_adventure_tasks(info), [{"id": 1, "name": "任务1"}])

    def test_missing_task_type_uses_client_int_slot_default_zero(self):
        row = task(task_id=20385159, value=100, target=100)
        del row['taskInfo']['taskType']
        info = {'rpgTaskProgressMap': {'20385159': row}, 'completedTaskSet': []}
        self.assertEqual(completed_adventure_tasks(info), [{'id': 20385159, 'name': '任务20385159'}])


if __name__ == "__main__":
    unittest.main()
