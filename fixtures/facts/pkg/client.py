"""A small message client used to test RepoMedic's fact index."""


class Base:
    def __init__(self):
        self.retries = 3


class Client(Base):
    timeout = 10

    def __init__(self, url, on_message=None, on_close=None):
        super().__init__()
        self.url = url
        self.on_message = on_message
        self.on_close = on_close
        self._reset()

    def _reset(self):
        self.buffer = []

    def connect(self):
        self.sock = open_socket(self.url, self.timeout)

    def send(self, data):
        """Send data over the open socket."""
        self.buffer.append(data)
        return self.sock.write(data)

    def receive(self, raw):
        if self.on_message:
            self.on_message(raw)

    def close(self):
        self.sock.close()


def open_socket(url, timeout):
    return None
