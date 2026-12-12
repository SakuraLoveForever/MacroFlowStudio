import multiprocessing
import unittest
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from macroflow.core.image_match import find_template_in_image
from macroflow.execution.shared_frame import create_shared_frame, open_shared_frame


def _read_in_child(name, lock, pipe):
    with pipe, open_shared_frame(name, lock) as reader:
        while pipe.recv() == 'read':
            pipe.send(reader.read())


class SharedFrameTests(unittest.TestCase):
    def test_child_reads_complete_frames_and_snapshots_survive_next_publish(self):
        context = multiprocessing.get_context('spawn')
        lock = context.Lock()
        with create_shared_frame(16, lock) as writer:
            name = writer.name
            controller, child = context.Pipe()
            process = context.Process(target=_read_in_child, args=(name, lock, child))
            process.start()
            child.close()
            try:
                with controller:
                    def read():
                        controller.send('read')
                        self.assertTrue(controller.poll(10), 'reader did not reply')
                        return controller.recv()

                    self.assertIsNone(read())
                    first_pixels = bytes(range(16))
                    self.assertEqual(writer.publish(first_pixels, width=2, height=2, stride=8), 1)
                    first = read()
                    self.assertEqual((first.sequence, first.width, first.height, first.stride), (1, 2, 2, 8))
                    self.assertEqual(first.data, first_pixels)

                    self.assertEqual(writer.publish(b'ABC', width=1, height=1, stride=3), 2)
                    second = read()
                    self.assertEqual((second.sequence, second.data), (2, b'ABC'))
                    self.assertEqual(first.data, first_pixels)
                    controller.send('stop')
                    process.join(10)
                    self.assertEqual(process.exitcode, 0)
            finally:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
                process.close()

        with self.assertRaises(FileNotFoundError):
            SharedMemory(name=name)

    def test_rejected_writes_preserve_previous_frame_and_sequence(self):
        lock = multiprocessing.get_context('spawn').Lock()
        with create_shared_frame(6, lock) as writer, open_shared_frame(writer.name, lock) as reader:
            writer.publish(b'ABCDEF', width=2, height=1, stride=6)
            for data, width, height, stride in (
                (b'ABCDEF', 3, 1, 6),
                (b'ABCDEF', 2, 2, 6),
                (b'ABCDEFGHIJKL', 2, 2, 6),
                (b'ABCDEF', 2, 0, 6),
            ):
                with self.subTest(width=width, height=height, stride=stride):
                    with self.assertRaises(ValueError):
                        writer.publish(data, width=width, height=height, stride=stride)
            snapshot = reader.read()
            self.assertEqual((snapshot.sequence, snapshot.data), (1, b'ABCDEF'))
            self.assertEqual(writer.publish(b'XYZ', width=1, height=1, stride=3), 2)

    def test_padded_snapshot_can_be_used_by_existing_template_matcher(self):
        rng = np.random.default_rng(123)
        width, height, stride = 20, 12, 64
        rows = rng.integers(0, 256, (height, stride), dtype=np.uint8)
        image = rows[:, :width * 3].reshape(height, width, 3)
        template = image[4:8, 7:12].copy()
        fixture_root = Path('.tmp/shared-frame-tests')
        fixture_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=fixture_root) as directory:
            path = Path(directory) / 'template.png'
            self.assertTrue(cv2.imwrite(str(path), template))
            lock = multiprocessing.get_context('spawn').Lock()
            with create_shared_frame(rows.nbytes, lock) as writer:
                writer.publish(rows.tobytes(), width=width, height=height, stride=stride)
                with open_shared_frame(writer.name, lock) as reader:
                    frame = reader.read()

            frame_rows = np.frombuffer(frame.data, dtype=np.uint8).reshape(frame.height, frame.stride)
            bgr = frame_rows[:, :frame.width * 3].reshape(frame.height, frame.width, 3)
            match = find_template_in_image(path, bgr, threshold=0.99)
            self.assertEqual((match['x'], match['y'], match['width'], match['height']), (7, 4, 5, 4))
