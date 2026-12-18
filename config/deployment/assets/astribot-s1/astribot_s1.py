"""Astribot S1 adapter for Embodit. Requires the separately installed vendor SDK."""

import threading
import time

import cv2
import numpy as np


class RobotAdapter:
    def __init__(self, config):
        from core.astribot_api.astribot_client import Astribot

        self.config = config
        # SDK/filter updates are independent of the model action timeline.
        self.rate_hz = float(config.get("rate_hz", 250))
        self.robot = Astribot(
            freq=self.rate_hz,
            high_control_rights=bool(config.get("high_control_rights", False)),
        )
        self.parts = [getattr(self.robot, name) for name in config["part_attributes"]]
        self.part_sizes = [int(value) for value in config.get("part_sizes", [7, 1, 7, 1])]
        self.frames = {}
        self.frame_received_at = {}
        self.maximum_frame_age_s = float(config.get("maximum_frame_age_s", 0.5))
        if not np.isfinite(self.maximum_frame_age_s) or self.maximum_frame_age_s <= 0:
            raise ValueError("maximum_frame_age_s must be positive")
        self.frame_dimensions = {}
        self.frame_condition = threading.Condition()
        self.preserve_compressed = bool(config.get("preserve_compressed", True))
        self.command_condition = threading.Condition()
        self.last_command = None
        self.command_sequence = 0
        self.sent_sequence = 0
        self.command_ack_timeout_s = float(
            config.get("command_ack_timeout_s", max(0.25, 3.0 / self.rate_hz))
        )
        self.sender_stop = threading.Event()
        self.sender_error = None
        self.sender_thread = None
        self.observation_started = False
        self.camera_activation_owned = False
        self.subscribers = []

    def _camera_callback(self):
        def receive(topic, message, source_width, source_height, array):
            if array is None:
                return
            name = self.robot.get_camera_name_from_topic_name(topic)
            if self.preserve_compressed:
                payload = np.asarray(array, dtype=np.uint8).reshape(-1).tobytes()
                if not payload:
                    return
                format_value = str(getattr(message, "format", "jpeg") or "jpeg").lower()
                encoding = "png" if "png" in format_value else "jpeg"
                width = int(source_width or 0)
                height = int(source_height or 0)
                if width <= 0 or height <= 0:
                    dimensions = self.frame_dimensions.get(name)
                    if dimensions is None:
                        decoded = cv2.imdecode(
                            np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR
                        )
                        if decoded is None:
                            raise ValueError(
                                "vendor camera returned an invalid compressed image"
                            )
                        height, width = decoded.shape[:2]
                        dimensions = (int(width), int(height))
                        self.frame_dimensions[name] = dimensions
                    width, height = dimensions
                frame = {
                    "encoding": encoding,
                    "data": payload,
                    "width": int(width),
                    "height": int(height),
                }
            else:
                frame = np.asarray(array).copy()
            with self.frame_condition:
                self.frames[name] = frame
                self.frame_received_at[name] = time.monotonic()
                self.frame_condition.notify_all()
        return receive

    def _state(self):
        values = self.robot.get_current_joints_position(names=self.parts)
        state = np.concatenate([np.asarray(value, dtype=np.float32).reshape(-1) for value in values])
        if len(state) != sum(self.part_sizes) or not np.isfinite(state).all():
            raise ValueError("vendor SDK returned an invalid joint state")
        return state

    def get_action_limits(self):
        reported = self.robot.get_joints_position_limit(names=self.parts)
        if not isinstance(reported, (list, tuple)) or len(reported) != 2:
            raise ValueError("vendor SDK returned invalid joint position limits")
        minimum = np.concatenate(
            [np.asarray(value, dtype=np.float64).reshape(-1) for value in reported[0]]
        )
        maximum = np.concatenate(
            [np.asarray(value, dtype=np.float64).reshape(-1) for value in reported[1]]
        )
        width = sum(self.part_sizes)
        if (
            len(minimum) != width
            or len(maximum) != width
            or not np.isfinite(minimum).all()
            or not np.isfinite(maximum).all()
            or np.any(minimum >= maximum)
        ):
            raise ValueError("vendor SDK returned invalid joint position limits")
        return {
            "minimum": minimum.tolist(),
            "maximum": maximum.tolist(),
        }

    def _split(self, row):
        values = np.asarray(row, dtype=np.float32).reshape(-1)
        if len(values) != sum(self.part_sizes) or not np.isfinite(values).all():
            raise ValueError(
                "action must contain exactly {} finite values".format(
                    sum(self.part_sizes)
                )
            )
        result = []
        offset = 0
        for size in self.part_sizes:
            result.append(values[offset : offset + size].tolist())
            offset += size
        return result

    def _start_sender(self):
        period = 1.0 / self.rate_hz

        def loop():
            deadline = time.monotonic()
            while not self.sender_stop.is_set():
                with self.command_condition:
                    command = None if self.last_command is None else self.last_command.copy()
                    sequence = self.command_sequence
                if command is not None:
                    try:
                        self.robot.set_joints_position(
                            self.parts,
                            self._split(command),
                            control_way=self.config.get("control_way", "filter"),
                            use_wbc=False,
                        )
                    except Exception as error:
                        with self.command_condition:
                            self.sender_error = error
                            self.sender_stop.set()
                            self.command_condition.notify_all()
                        return
                    with self.command_condition:
                        self.sent_sequence = max(self.sent_sequence, sequence)
                        self.command_condition.notify_all()
                deadline += period
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    self.sender_stop.wait(remaining)
                else:
                    deadline = time.monotonic()

        self.sender_thread = threading.Thread(target=loop, daemon=True)
        self.sender_thread.start()

    def start_observation(self):
        if self.observation_started:
            return
        camera_names = [camera["name"] for camera in self.config["cameras"]]
        info = self.robot.get_cameras_info()
        already_active = all(info.get(name, {}).get("activate") is True for name in camera_names)
        try:
            if not already_active:
                if self.robot.activate_camera() is not True:
                    raise RuntimeError("vendor camera activation request failed")
                self.camera_activation_owned = True
                deadline = time.monotonic() + float(self.config.get("camera_startup_timeout_s", 20))
                while time.monotonic() < deadline:
                    info = self.robot.get_cameras_info()
                    if all(info.get(name, {}).get("activate") is True for name in camera_names):
                        break
                    time.sleep(0.25)
                else:
                    raise TimeoutError("vendor cameras did not activate")
            shared_callback = self._camera_callback()
            self.subscribers = [
                self.robot.register_image_callback(
                    camera["name"],
                    camera.get("image_type", "color"),
                    shared_callback,
                    need_decode=not self.preserve_compressed,
                )
                for camera in self.config["cameras"]
            ]
            if any(subscriber is None for subscriber in self.subscribers):
                raise RuntimeError("vendor camera callback registration failed")
            self._wait_frames(camera_names)
            self.observation_started = True
        except Exception:
            self.stop_observation()
            raise

    def start(self):
        self.start_observation()
        with self.command_condition:
            self.last_command = self._state()
        self._start_sender()

    def _wait_frames(self, names):
        deadline = time.monotonic() + float(self.config.get("observation_timeout_s", 3))
        with self.frame_condition:
            while not set(names).issubset(self.frames):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("vendor camera observation timed out")
                self.frame_condition.wait(remaining)
            result = {}
            for name in names:
                age = time.monotonic() - self.frame_received_at.get(name, 0.0)
                if age > self.maximum_frame_age_s:
                    raise TimeoutError("stale camera {}: {:.3f}s".format(name, age))
                frame = self.frames[name]
                if isinstance(frame, dict):
                    result[name] = {**frame, "data": bytes(frame["data"])}
                else:
                    result[name] = frame.copy()
            return result

    def observe(self):
        if self.sender_error is not None:
            raise RuntimeError("vendor command sender failed: {}".format(self.sender_error))
        cameras = self.config["cameras"]
        frames = self._wait_frames([camera["name"] for camera in cameras])
        quality = int(self.config.get("jpeg_quality", 85))
        observations = {}
        for camera in cameras:
            # Robot adapters publish sensor-native observations. Model-specific
            # geometric preprocessing belongs to the model provider so the
            # checkpoint's training transform is applied exactly once.
            frame = frames[camera["name"]]
            if isinstance(frame, dict):
                observations[camera["observation_key"]] = frame
            else:
                height, width = frame.shape[:2]
                ok, encoded = cv2.imencode(
                    ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality]
                )
                if not ok:
                    raise ValueError("camera JPEG encoding failed")
                observations[camera["observation_key"]] = {
                    "encoding": "jpeg",
                    "data": encoded.tobytes(),
                    "width": int(width),
                    "height": int(height),
                }
        observations["observation/state"] = self._state().tolist()
        return observations

    def apply_action(self, row):
        if self.sender_error is not None:
            raise RuntimeError("vendor command sender failed: {}".format(self.sender_error))
        command = np.asarray(row, dtype=np.float32).reshape(-1)
        if len(command) != sum(self.part_sizes) or not np.isfinite(command).all():
            raise ValueError(
                "action must contain exactly {} finite values".format(
                    sum(self.part_sizes)
                )
            )
        with self.command_condition:
            if self.sender_stop.is_set():
                raise RuntimeError("vendor command sender is stopped")
            self.command_sequence += 1
            sequence = self.command_sequence
            self.last_command = command.copy()
            deadline = time.monotonic() + self.command_ack_timeout_s
            while self.sent_sequence < sequence:
                if self.sender_error is not None:
                    raise RuntimeError(
                        "vendor command sender failed: {}".format(self.sender_error)
                    )
                if self.sender_stop.is_set():
                    raise RuntimeError("vendor command sender stopped before sending action")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "vendor command was not sent within {:.3f}s".format(
                            self.command_ack_timeout_s
                        )
                    )
                self.command_condition.wait(remaining)

    def stop_observation(self):
        for subscriber in self.subscribers:
            unregister = getattr(subscriber, "unregister", None)
            if callable(unregister):
                unregister()
        self.subscribers = []
        self.observation_started = False
        if self.camera_activation_owned:
            try:
                self.robot.deactivate_camera()
            finally:
                self.camera_activation_owned = False

    def stop(self):
        self.sender_stop.set()
        with self.command_condition:
            self.command_condition.notify_all()
        if self.sender_thread is not None:
            self.sender_thread.join(timeout=2)
        try:
            self.robot.stop_robot()
        finally:
            self.stop_observation()
