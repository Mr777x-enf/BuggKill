"""Process-wide rolling quota for synchronous embedding workers."""
import threading
import time
from collections import deque


class EmbeddingRateLimiter:
    def __init__(self, rpm, tpm, clock=time.monotonic, sleep=time.sleep):
        if min(rpm, tpm) <= 0:
            raise ValueError("Embedding budgets must be positive")
        self.rpm, self.tpm = rpm, tpm
        self.clock, self.sleep = clock, sleep
        self.history = deque()
        self.used = 0
        self.lock = threading.Lock()

    def acquire(self, tokens: int):
        if not 0 < tokens <= self.tpm:
            raise ValueError("Input exceeds embedding minute budget")
        while True:
            with self.lock:
                now = self.clock()
                while self.history and now - self.history[0][0] >= 60:
                    self.used -= self.history.popleft()[1]
                if len(self.history) < self.rpm and self.used + tokens <= self.tpm:
                    self.history.append((now, tokens))
                    self.used += tokens
                    return
                delay = self.history[0][0] + 60 - now
            self.sleep(max(delay, 0.01))
