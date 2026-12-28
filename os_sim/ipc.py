"""处理机与调度器之间的消息机制。"""
import queue
import threading


class Message:
    __slots__ = ("kind", "payload", "sender")

    def __init__(self, kind, sender="", payload=None):
        """构造一条消息：kind 类型、sender 发送者、payload 附带数据（默认空 dict）。"""
        self.kind = kind
        self.sender = sender
        self.payload = payload if payload is not None else {}

    def __repr__(self):
        """返回便于调试的 Message 文本表示。"""
        return f"Message(kind={self.kind}, sender={self.sender}, payload={self.payload!r})"


class Mailbox:
    """一个命名邮箱，相当于一条消息队列。"""

    def __init__(self):
        """创建一个空的消息邮箱（内部是 queue.Queue）。"""
        self._q = queue.Queue()

    def send(self, msg):
        """向本邮箱投递一条消息（非阻塞）。"""
        self._q.put(msg)

    def receive(self, timeout=None):
        """取出下一条消息；超过 timeout 仍无消息时返回 None。"""
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def drain(self):
        """一次取出邮箱中的全部消息并返回列表（非阻塞）。"""
        msgs = []
        while True:
            try:
                msgs.append(self._q.get_nowait())
            except queue.Empty:
                return msgs


class MessageBus:
    """消息总线：按名字创建邮箱，发送方投递 Message。"""

    def __init__(self):
        """创建消息总线：一组按名字索引的邮箱和一把锁。"""
        self._boxes = {}
        self._lock = threading.Lock()

    def create(self, name):
        """按名字取或建一个邮箱并返回。"""
        with self._lock:
            box = self._boxes.get(name)
            if box is None:
                box = Mailbox()
                self._boxes[name] = box
            return box

    def send(self, name, msg):
        """把消息投递到指定名字的邮箱；邮箱不存在抛 KeyError。"""
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            raise KeyError("no mailbox: " + str(name))
        box.send(msg)

    def receive(self, name, timeout=None):
        """从指定名字的邮箱读一条消息（可带超时）。"""
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            raise KeyError("no mailbox: " + str(name))
        return box.receive(timeout)

    def drain(self, name):
        """取出指定邮箱里的全部消息；邮箱不存在返回空列表。"""
        with self._lock:
            box = self._boxes.get(name)
        if box is None:
            return []
        return box.drain()
