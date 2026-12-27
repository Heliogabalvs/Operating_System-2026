"""处理机与调度器之间的消息机制。"""
import queue
import threading


class Message:
    __slots__ = ("kind", "sender", "payload")

    def __init__(self, kind, sender="", payload=None):
        self.kind = kind
        self.sender = sender
        self.payload = payload if payload is not None else {}

    def __repr__(self):
        return "Message(kind=%s, sender=%s, payload=%r)" % (self.kind, self.sender, self.payload)


class Mailbox:
    """一个命名邮箱，相当于一条消息队列。"""

    def __init__(self):
        self._q = queue.Queue()

    def send(self, msg):
        self._q.put(msg)

    def receive(self, timeout=None):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self):
        msgs = []
        while True:
            try:
                msgs.append(self._q.get_nowait())
            except queue.Empty:
                return msgs


class MessageBus:
    """消息总线：按名字创建邮箱，发送方投递 Message。"""

    def __init__(self):
        self._boxes = {}
        self._lock = threading.Lock()

    def create(self, name):
        with self._lock:
            box = self._boxes.get(name)
            if box is None:
                box = Mailbox()
                self._boxes[name] = box
            return box

    def send(self, name, msg):
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            raise KeyError("no mailbox: " + str(name))
        box.send(msg)

    def receive(self, name, timeout=None):
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            raise KeyError("no mailbox: " + str(name))
        return box.receive(timeout)

    def drain(self, name):
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            return []
        return box.drain()
