import json
import math
import os
import random
import re
import time
import traceback
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

from selenium import webdriver
from selenium.common.exceptions import (
    InvalidSessionIdException,
    JavascriptException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait


# =========================
# Config
# =========================

GAME_URL = "https://0x0800.github.io/2048-CUPCAKES/"
LOCAL_STORAGE_KEY = "gameStateCupcakes"
BOARD_SIZE = 4

# Browser
BROWSER = "chrome"  # "safari" or "chrome"
HEADLESS = True
WINDOW_WIDTH = 1800
WINDOW_HEIGHT = 1400
MAXIMIZE_WINDOW = True

# Runtime
RESET_ON_START = True
HOLD_BROWSER_OPEN_AT_END = False

# Faster browser pacing
MOVE_DELAY = 0.03
STATE_RETRY_SLEEP = 0.015
STATE_RETRIES = 4
POLL_INTERVAL = 0.02
SEND_MOVE_TIMEOUT = 0.60

# Bot
BASE_MAX_DEPTH = 7
BASE_TIME_LIMIT_PER_MOVE = 0.50
PRINT_MOVE_SCORES = True
PRINT_SEARCH_INFO = True

# Logs
SAVE_RUN_LOGS = True
SAVE_SCREENSHOTS_AT_MILESTONES = False
LOG_DIR = "cupcake_runs"

# Strong bottom-left strategy
MOVE_ORDER = ["left", "down", "up", "right"]
KEY_BY_MOVE = {
    "up": Keys.ARROW_UP,
    "right": Keys.ARROW_RIGHT,
    "down": Keys.ARROW_DOWN,
    "left": Keys.ARROW_LEFT,
}

MILESTONES = {512, 1024, 2048, 4096}
NUM_GAMES = 5  # set > 1 to run multiple games and collect aggregate stats


# =========================
# Utilities
# =========================

def board_to_tuple(board: List[List[int]]) -> Tuple[Tuple[int, ...], ...]:
    return tuple(tuple(row) for row in board)


def clone_board(board: List[List[int]]) -> List[List[int]]:
    return [row[:] for row in board]


def log2_or_zero(x: int) -> float:
    return math.log2(x) if x > 0 else 0.0


def max_tile(board: List[List[int]]) -> int:
    return max(max(row) for row in board) if board else 0


def print_board(board: List[List[int]]) -> None:
    print("-" * 33)
    for row in board:
        print("".join(f"{v:>8}" if v else f"{'.':>8}" for v in row))
    print("-" * 33)


def is_all_zero_board(board: List[List[int]]) -> bool:
    return all(cell == 0 for row in board for cell in row)


# =========================
# Local 2048 simulator
# =========================

class BoardSimulator:
    @staticmethod
    def transpose(board: List[List[int]]) -> List[List[int]]:
        return [list(row) for row in zip(*board)]

    @staticmethod
    def reverse_rows(board: List[List[int]]) -> List[List[int]]:
        return [list(reversed(row)) for row in board]

    @staticmethod
    def merge_row_left(row: List[int]) -> Tuple[List[int], bool]:
        compressed = [x for x in row if x != 0]
        merged: List[int] = []
        i = 0

        while i < len(compressed):
            if i + 1 < len(compressed) and compressed[i] == compressed[i + 1]:
                merged.append(compressed[i] * 2)
                i += 2
            else:
                merged.append(compressed[i])
                i += 1

        merged.extend([0] * (BOARD_SIZE - len(merged)))
        changed = merged != row
        return merged, changed

    @classmethod
    def move_left(cls, board: List[List[int]]) -> Tuple[List[List[int]], bool]:
        new_board = []
        changed = False
        for row in board:
            merged_row, row_changed = cls.merge_row_left(row)
            new_board.append(merged_row)
            changed = changed or row_changed
        return new_board, changed

    @classmethod
    def move_right(cls, board: List[List[int]]) -> Tuple[List[List[int]], bool]:
        reversed_board = cls.reverse_rows(board)
        moved, changed = cls.move_left(reversed_board)
        return cls.reverse_rows(moved), changed

    @classmethod
    def move_up(cls, board: List[List[int]]) -> Tuple[List[List[int]], bool]:
        transposed = cls.transpose(board)
        moved, changed = cls.move_left(transposed)
        return cls.transpose(moved), changed

    @classmethod
    def move_down(cls, board: List[List[int]]) -> Tuple[List[List[int]], bool]:
        transposed = cls.transpose(board)
        moved, changed = cls.move_right(transposed)
        return cls.transpose(moved), changed

    @classmethod
    def apply_move(cls, board: List[List[int]], move: str) -> Tuple[List[List[int]], bool]:
        if move == "left":
            return cls.move_left(board)
        if move == "right":
            return cls.move_right(board)
        if move == "up":
            return cls.move_up(board)
        if move == "down":
            return cls.move_down(board)
        raise ValueError(f"Unknown move: {move}")

    @staticmethod
    def empty_cells(board: List[List[int]]) -> List[Tuple[int, int]]:
        cells = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board[r][c] == 0:
                    cells.append((r, c))
        return cells

    @classmethod
    def valid_moves(cls, board: List[List[int]]) -> List[str]:
        valid = []
        for move in MOVE_ORDER:
            _, changed = cls.apply_move(board, move)
            if changed:
                valid.append(move)
        return valid

    @classmethod
    def can_move(cls, board: List[List[int]]) -> bool:
        return len(cls.valid_moves(board)) > 0

    @staticmethod
    def merge_potential(board: List[List[int]]) -> int:
        merges = 0
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board[r][c] == 0:
                    continue
                if c + 1 < BOARD_SIZE and board[r][c] == board[r][c + 1]:
                    merges += 1
                if r + 1 < BOARD_SIZE and board[r][c] == board[r + 1][c]:
                    merges += 1
        return merges


# =========================
# Bot
# =========================

class DangerAwareCornerBot:
    def __init__(self, max_depth: int = 6, time_limit: float = 0.22):
        self.base_max_depth = max_depth
        self.base_time_limit = time_limit

        self.current_max_depth = max_depth
        self.current_time_limit = time_limit

        self.cache: Dict[Tuple[Tuple[Tuple[int, ...], ...], int, bool], float] = {}
        self.start_time = 0.0

        self.anchor = (3, 0)  # bottom-left

        self.snake_weights = [
            [2, 4, 8, 16],
            [256, 128, 64, 32],
            [512, 1024, 2048, 4096],
            [65536, 32768, 16384, 8192],
        ]

        self.path = [
            (3, 0), (3, 1), (3, 2), (3, 3),
            (2, 3), (2, 2), (2, 1), (2, 0),
            (1, 0), (1, 1), (1, 2), (1, 3),
            (0, 3), (0, 2), (0, 1), (0, 0),
        ]

        self.recent_boards: Deque[Tuple[Tuple[int, ...], ...]] = deque(maxlen=16)
        self.recent_moves: Deque[str] = deque(maxlen=16)

    def time_exceeded(self) -> bool:
        return (time.time() - self.start_time) >= self.current_time_limit

    def is_anchor_broken(self, board: List[List[int]]) -> bool:
        return board[self.anchor[0]][self.anchor[1]] != max_tile(board)

    def is_danger_state(self, board: List[List[int]]) -> bool:
        empties = len(BoardSimulator.empty_cells(board))
        valid_moves = len(BoardSimulator.valid_moves(board))
        return empties <= 2 or valid_moves <= 2 or self.is_anchor_broken(board)

    def is_severe_danger_state(self, board: List[List[int]]) -> bool:
        empties = len(BoardSimulator.empty_cells(board))
        valid_moves = len(BoardSimulator.valid_moves(board))
        return empties <= 1 or valid_moves <= 2 or (
            self.is_anchor_broken(board) and empties <= 3
        )

    def compute_search_budget(self, board: List[List[int]]) -> Tuple[int, float]:
        empties = len(BoardSimulator.empty_cells(board))
        valid_moves = len(BoardSimulator.valid_moves(board))
        anchor_broken = self.is_anchor_broken(board)

        depth = self.base_max_depth
        time_limit = self.base_time_limit

        # Open boards should search faster.
        if empties >= 8:
            depth = max(3, self.base_max_depth - 2)
            time_limit = max(0.08, self.base_time_limit - 0.10)
        elif empties >= 6:
            depth = max(4, self.base_max_depth - 1)
            time_limit = max(0.12, self.base_time_limit - 0.05)

        # Tight boards get extra search.
        if empties <= 4:
            depth += 1
            time_limit += 0.05

        if empties <= 2:
            depth += 1
            time_limit += 0.08

        if valid_moves <= 2:
            depth += 1
            time_limit += 0.06

        if anchor_broken:
            depth += 1
            time_limit += 0.05

        depth = min(depth, self.base_max_depth + 3)
        time_limit = min(time_limit, self.base_time_limit + 0.28)

        return depth, time_limit

    def choose_moves_ranked(
        self,
        board: List[List[int]],
    ) -> Tuple[List[Tuple[str, float]], Dict[str, float]]:
        self.start_time = time.time()
        self.current_max_depth, self.current_time_limit = self.compute_search_budget(board)

        valid_moves = BoardSimulator.valid_moves(board)
        if not valid_moves:
            return [], {
                "danger": float(self.is_danger_state(board)),
                "depth": float(self.current_max_depth),
                "time_limit": self.current_time_limit,
            }

        best_scores: Dict[str, float] = {}

        for move in valid_moves:
            next_board, changed = BoardSimulator.apply_move(board, move)
            if changed:
                best_scores[move] = self.quick_move_score(next_board, move)

        for depth in range(2, self.current_max_depth + 1):
            if self.time_exceeded():
                break

            self.cache.clear()
            current_scores: Dict[str, float] = {}
            ordered_root_moves = self.order_moves(board, valid_moves)

            for move in ordered_root_moves:
                if self.time_exceeded():
                    break

                next_board, changed = BoardSimulator.apply_move(board, move)
                if not changed:
                    continue

                score = self.expectimax(next_board, depth - 1, is_chance=True)
                score += self.direction_bias(move)
                current_scores[move] = score

            if current_scores:
                best_scores.update(current_scores)

        ranked_moves = sorted(best_scores.items(), key=lambda x: x[1], reverse=True)

        # Only do rollout reranking in severe danger. This keeps play faster.
        if self.is_severe_danger_state(board) and len(ranked_moves) >= 2:
            top_candidates = ranked_moves[:2]
            reranked = []

            for move, base_score in top_candidates:
                rollout = self.rollout_score(board, move, trials=4, steps=8)
                combined = base_score * 0.72 + rollout * 0.28
                reranked.append((move, combined))

            reranked.sort(key=lambda x: x[1], reverse=True)
            reranked_names = {m for m, _ in reranked}
            remaining = [item for item in ranked_moves if item[0] not in reranked_names]
            ranked_moves = reranked + remaining

        info = {
            "danger": float(self.is_danger_state(board)),
            "depth": float(self.current_max_depth),
            "time_limit": self.current_time_limit,
        }
        return ranked_moves, info

    def expectimax(self, board: List[List[int]], depth: int, is_chance: bool) -> float:
        if self.time_exceeded():
            return self.evaluate(board)

        key = (board_to_tuple(board), depth, is_chance)
        if key in self.cache:
            return self.cache[key]

        if depth == 0 or not BoardSimulator.can_move(board):
            value = self.evaluate(board)
            self.cache[key] = value
            return value

        if is_chance:
            empties = BoardSimulator.empty_cells(board)
            if not empties:
                value = self.expectimax(board, depth - 1, is_chance=False)
                self.cache[key] = value
                return value

            cells_to_consider = empties

            # More aggressive pruning when the board is open.
            if len(empties) > 6 and not self.is_danger_state(board):
                limit = 4 if len(empties) >= 8 else 5
                cells_to_consider = sorted(
                    empties,
                    key=lambda rc: self.snake_weights[rc[0]][rc[1]],
                    reverse=True,
                )[:limit]

            total = 0.0
            weight_sum = 0.0

            for r, c in cells_to_consider:
                for tile_value, prob in ((2, 0.9), (4, 0.1)):
                    next_board = clone_board(board)
                    next_board[r][c] = tile_value
                    w = prob / len(cells_to_consider)
                    total += w * self.expectimax(next_board, depth - 1, is_chance=False)
                    weight_sum += w

            value = total / weight_sum if weight_sum > 0 else self.evaluate(board)
            self.cache[key] = value
            return value

        best = -math.inf
        ordered_moves = self.order_moves(board, BoardSimulator.valid_moves(board))

        for move in ordered_moves:
            next_board, changed = BoardSimulator.apply_move(board, move)
            if not changed:
                continue
            best = max(best, self.expectimax(next_board, depth - 1, is_chance=True))

        self.cache[key] = best
        return best

    def order_moves(self, board: List[List[int]], moves: List[str]) -> List[str]:
        scored = []
        for move in moves:
            next_board, changed = BoardSimulator.apply_move(board, move)
            if not changed:
                continue
            score = self.quick_move_score(next_board, move)
            scored.append((move, score))

        scored.sort(key=lambda x: x[1], reverse=True)
        return [move for move, _ in scored]

    def direction_bias(self, move: str) -> float:
        biases = {
            "left": 90.0,
            "down": 70.0,
            "up": -25.0,
            "right": -120.0,
        }
        return biases.get(move, 0.0)

    def repetition_penalty(self, board: List[List[int]]) -> float:
        current = board_to_tuple(board)
        repeats = sum(1 for b in self.recent_boards if b == current)
        return float(repeats)

    def move_cycle_penalty(self, move: str) -> float:
        if not self.recent_moves:
            return 0.0

        penalty = 0.0
        last = self.recent_moves[-1]

        opposite_pairs = {
            ("up", "down"),
            ("down", "up"),
            ("left", "right"),
            ("right", "left"),
        }
        if (last, move) in opposite_pairs:
            penalty += 1.0

        # Penalize 2-move oscillations a bit more.
        if len(self.recent_moves) >= 2 and self.recent_moves[-2] == move and last != move:
            penalty += 0.6

        return penalty

    def quick_move_score(self, board: List[List[int]], move: str) -> float:
        repetition = self.repetition_penalty(board)
        cycle = self.move_cycle_penalty(move)

        return (
            self.evaluate(board)
            + self.direction_bias(move)
            - repetition * 500.0
            - cycle * 220.0
        )

    def top_tiles(self, board: List[List[int]], k: int = 4) -> List[Tuple[int, int, int]]:
        vals = []
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board[r][c] > 0:
                    vals.append((board[r][c], r, c))
        vals.sort(reverse=True, key=lambda x: x[0])
        return vals[:k]

    def anchor_path_index(self, r: int, c: int) -> int:
        for i, (pr, pc) in enumerate(self.path):
            if pr == r and pc == c:
                return i
        return len(self.path)

    def monotonicity_score(self, board: List[List[int]]) -> float:
        """Returns <= 0: 0 for a perfectly monotonic board, more negative for disorder.

        Each row and column is scored independently by the better of its two
        possible monotonic directions (increasing or decreasing), so the snake
        layout (alternating directions per row) is naturally rewarded.
        """
        score = 0.0
        for r in range(BOARD_SIZE):
            desc = inc = 0.0
            for c in range(BOARD_SIZE - 1):
                v1 = log2_or_zero(board[r][c])
                v2 = log2_or_zero(board[r][c + 1])
                if v1 > v2:
                    inc += v1 - v2
                elif v2 > v1:
                    desc += v2 - v1
            score -= min(desc, inc)

        for c in range(BOARD_SIZE):
            desc = inc = 0.0
            for r in range(BOARD_SIZE - 1):
                v1 = log2_or_zero(board[r][c])
                v2 = log2_or_zero(board[r + 1][c])
                if v1 > v2:
                    inc += v1 - v2
                elif v2 > v1:
                    desc += v2 - v1
            score -= min(desc, inc)

        return score

    def top_tile_structure_penalty(self, board: List[List[int]]) -> float:
        tops = self.top_tiles(board, k=4)
        if not tops:
            return 0.0

        penalty = 0.0
        _, r0, c0 = tops[0]

        if (r0, c0) != self.anchor:
            penalty += 8.0 + abs(self.anchor[0] - r0) + abs(self.anchor[1] - c0)

        prev_idx = -1
        for _, r, c in tops:
            idx = self.anchor_path_index(r, c)
            if idx < prev_idx:
                penalty += 3.0 + (prev_idx - idx) * 1.5
            prev_idx = idx

        return penalty

    def fixed_snake_score(self, board: List[List[int]]) -> float:
        score = 0.0
        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                score += log2_or_zero(board[r][c]) * self.snake_weights[r][c]
        return score

    def path_monotonic_penalty(self, board: List[List[int]]) -> float:
        values = [log2_or_zero(board[r][c]) for r, c in self.path if board[r][c] != 0]
        penalty = 0.0

        for i in range(len(values) - 1):
            if values[i + 1] > values[i]:
                penalty += values[i + 1] - values[i]

        return penalty

    def smoothness(self, board: List[List[int]]) -> float:
        penalty = 0.0

        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board[r][c] == 0:
                    continue

                current = log2_or_zero(board[r][c])

                nc = c + 1
                while nc < BOARD_SIZE and board[r][nc] == 0:
                    nc += 1
                if nc < BOARD_SIZE and board[r][nc] != 0:
                    penalty += abs(current - log2_or_zero(board[r][nc]))

                nr = r + 1
                while nr < BOARD_SIZE and board[nr][c] == 0:
                    nr += 1
                if nr < BOARD_SIZE and board[nr][c] != 0:
                    penalty += abs(current - log2_or_zero(board[nr][c]))

        return penalty

    def corner_penalty(self, board: List[List[int]], largest: int) -> float:
        if board[self.anchor[0]][self.anchor[1]] == largest:
            return 0.0

        for r in range(BOARD_SIZE):
            for c in range(BOARD_SIZE):
                if board[r][c] == largest:
                    return abs(self.anchor[0] - r) + abs(self.anchor[1] - c) + 1.0

        return 4.0

    def edge_chain_bonus(self, board: List[List[int]]) -> float:
        bonus = 0.0
        bottom = [log2_or_zero(board[3][c]) for c in range(BOARD_SIZE)]
        left_col = [log2_or_zero(board[r][0]) for r in range(BOARD_SIZE - 1, -1, -1)]

        for i in range(BOARD_SIZE - 1):
            if bottom[i] >= bottom[i + 1]:
                bonus += 2.0 + (bottom[i] - bottom[i + 1]) * 0.45
            else:
                bonus -= 5.0 + (bottom[i + 1] - bottom[i]) * 1.0

        for i in range(BOARD_SIZE - 1):
            if left_col[i] >= left_col[i + 1]:
                bonus += 2.0 + (left_col[i] - left_col[i + 1]) * 0.45
            else:
                bonus -= 5.0 + (left_col[i + 1] - left_col[i]) * 1.0

        return bonus

    def crowding_penalty(self, board: List[List[int]]) -> float:
        empties = len(BoardSimulator.empty_cells(board))
        valid_moves = len(BoardSimulator.valid_moves(board))
        penalty = 0.0

        if empties <= 3:
            penalty += (4 - empties) * 1.5

        if valid_moves <= 2:
            penalty += (3 - valid_moves) * 2.0

        return penalty

    def _compute_features(self, board: List[List[int]]) -> Dict[str, float]:
        empties = len(BoardSimulator.empty_cells(board))
        merges = BoardSimulator.merge_potential(board)
        largest = max_tile(board)
        valid_count = len(BoardSimulator.valid_moves(board))
        return {
            "empties": float(empties),
            "merges": float(merges),
            "max_tile": float(largest),
            "valid_moves": float(valid_count),
            "snake": self.fixed_snake_score(board),
            "path_penalty": self.path_monotonic_penalty(board),
            "monotonicity": self.monotonicity_score(board),
            "smoothness": self.smoothness(board),
            "corner_penalty": self.corner_penalty(board, largest),
            "edge_bonus": self.edge_chain_bonus(board),
            "dead_end_penalty": float(max(0, 3 - valid_count)),
            "crowd_penalty": self.crowding_penalty(board),
            "top_structure_penalty": self.top_tile_structure_penalty(board),
        }

    def _eval_features(self, f: Dict[str, float]) -> float:
        return (
            f["empties"] * 330.0
            + f["merges"] * 100.0
            + log2_or_zero(f["max_tile"]) * 180.0
            + f["snake"] * 0.0035
            + f["monotonicity"] * 35.0
            + f["edge_bonus"] * 150.0
            - f["smoothness"] * 10.0
            - f["path_penalty"] * 75.0
            - f["corner_penalty"] * 1500.0
            - f["dead_end_penalty"] * 420.0
            - f["crowd_penalty"] * 120.0
            - f["top_structure_penalty"] * 260.0
        )

    def evaluate(self, board: List[List[int]]) -> float:
        return self._eval_features(self._compute_features(board))

    def spawn_random_tile(self, board: List[List[int]]) -> List[List[int]]:
        next_board = clone_board(board)
        empties = BoardSimulator.empty_cells(next_board)
        if not empties:
            return next_board

        r, c = random.choice(empties)
        next_board[r][c] = 2 if random.random() < 0.9 else 4
        return next_board

    def greedy_followup_move(self, board: List[List[int]]) -> Optional[str]:
        moves = BoardSimulator.valid_moves(board)
        if not moves:
            return None

        scored = []
        for move in moves:
            nb, changed = BoardSimulator.apply_move(board, move)
            if changed:
                scored.append((move, self.quick_move_score(nb, move)))

        if not scored:
            return None

        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[0][0]

    def rollout_once(self, board: List[List[int]], first_move: str, steps: int = 8) -> float:
        current, changed = BoardSimulator.apply_move(board, first_move)
        if not changed:
            return -1e9

        current = self.spawn_random_tile(current)

        for _ in range(steps):
            move = self.greedy_followup_move(current)
            if move is None:
                break

            current, changed = BoardSimulator.apply_move(current, move)
            if not changed:
                break

            current = self.spawn_random_tile(current)

        return self.evaluate(current)

    def rollout_score(self, board: List[List[int]], move: str, trials: int = 4, steps: int = 8) -> float:
        total = 0.0
        for _ in range(trials):
            total += self.rollout_once(board, move, steps=steps)
        return total / trials

    def feature_breakdown(self, board: List[List[int]]) -> Dict[str, float]:
        f = self._compute_features(board)
        f["total_eval"] = self._eval_features(f)
        return f


# =========================
# Logger
# =========================

class RunLogger:
    def __init__(self, enabled: bool = True, base_dir: str = "cupcake_runs"):
        self.enabled = enabled
        self.run_dir: Optional[Path] = None
        self.events_path: Optional[Path] = None
        self.summary_path: Optional[Path] = None
        self.records: List[Dict] = []

        if not self.enabled:
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        self.run_dir = Path(base_dir) / f"run_{timestamp}"
        self.run_dir.mkdir(parents=True, exist_ok=True)

        self.events_path = self.run_dir / "events.jsonl"
        self.summary_path = self.run_dir / "summary.json"

    def log_event(self, payload: Dict) -> None:
        if not self.enabled or self.events_path is None:
            return

        self.records.append(payload)
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload) + "\n")

    def save_summary(self) -> None:
        if not self.enabled or self.summary_path is None:
            return

        if not self.records:
            return

        final = self.records[-1]
        max_seen = max((r.get("max_tile", 0) for r in self.records), default=0)
        total_moves = len([r for r in self.records if r.get("type") == "move"])
        danger_moves = len([
            r for r in self.records
            if r.get("type") == "move" and r.get("danger_mode")
        ])

        summary = {
            "moves_logged": total_moves,
            "max_tile_seen": max_seen,
            "danger_moves": danger_moves,
            "final_record": final,
        }

        with self.summary_path.open("w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)

    def save_screenshot(self, driver: webdriver.Remote, name: str) -> None:
        if not self.enabled or self.run_dir is None:
            return
        path = self.run_dir / f"{name}.png"
        try:
            driver.save_screenshot(str(path))
        except Exception:
            pass


# =========================
# Selenium browser wrapper
# =========================

class Cupcake2048Browser:
    def __init__(self, browser: str = "safari", headless: bool = False):
        self.browser = browser.lower()
        self.headless = headless
        self.driver = self._build_driver()
        self.wait = WebDriverWait(self.driver, 10)
        self._configure_window()
        self.last_good_state: Optional[Dict] = None

    def _build_driver(self):
        if self.browser == "safari":
            if self.headless:
                print("Safari headless is not supported here. Continuing without headless.")
            return webdriver.Safari()

        if self.browser == "chrome":
            options = ChromeOptions()
            if self.headless:
                options.add_argument("--headless=new")
            options.add_argument(f"--window-size={WINDOW_WIDTH},{WINDOW_HEIGHT}")
            options.add_argument("--disable-gpu")
            options.add_argument("--log-level=3")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("--disable-extensions")

            chrome_binary = os.getenv(
                "CHROME_BINARY",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            )
            chromedriver_path = os.getenv("CHROMEDRIVER")

            if chrome_binary and os.path.exists(chrome_binary):
                options.binary_location = chrome_binary

            if chromedriver_path:
                service = ChromeService(executable_path=chromedriver_path)
                return webdriver.Chrome(service=service, options=options)

            return webdriver.Chrome(options=options)

        raise ValueError("BROWSER must be 'safari' or 'chrome'.")

    def _configure_window(self) -> None:
        try:
            self.driver.set_window_size(WINDOW_WIDTH, WINDOW_HEIGHT)
            if MAXIMIZE_WINDOW:
                self.driver.maximize_window()
        except Exception:
            pass

    def open(self) -> None:
        self.driver.get(GAME_URL)
        self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, ".tile-container")))
        time.sleep(0.25)

    def reset_game(self) -> None:
        self.driver.execute_script(
            f"window.localStorage.removeItem('{LOCAL_STORAGE_KEY}');"
        )
        self.driver.refresh()
        self.wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, ".tile-container")))
        time.sleep(0.20)

    def close(self) -> None:
        self.driver.quit()

    def _read_state_from_local_storage(self) -> Optional[Dict]:
        raw = self.driver.execute_script(
            f"return window.localStorage.getItem('{LOCAL_STORAGE_KEY}');"
        )
        if not raw:
            return None

        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None

        cells = data["grid"]["cells"]
        board = [[0] * BOARD_SIZE for _ in range(BOARD_SIZE)]

        for x in range(BOARD_SIZE):
            for y in range(BOARD_SIZE):
                tile = cells[x][y]
                if tile:
                    board[y][x] = int(tile["value"])

        return {
            "board": board,
            "score": data.get("score"),
            "points": data.get("points"),
            "won": bool(data.get("won", False)),
            "over": bool(data.get("over", False)),
            "keep_playing": bool(data.get("keepPlaying", False)),
        }

    def _read_board_from_dom(self) -> List[List[int]]:
        board = [[0] * BOARD_SIZE for _ in range(BOARD_SIZE)]

        tile_classes = self.driver.execute_script(
            """
            return Array.from(document.querySelectorAll('.tile-container .tile'))
              .map(el => el.className || '');
            """
        ) or []

        for classes in tile_classes:
            value_match = re.search(r"(?:^|\s)tile-(\d+)(?:\s|$)", classes)
            pos_match = re.search(r"(?:^|\s)tile-position-(\d)-(\d)(?:\s|$)", classes)

            if not value_match or not pos_match:
                continue

            value = int(value_match.group(1))
            x = int(pos_match.group(1)) - 1
            y = int(pos_match.group(2)) - 1

            if 0 <= x < BOARD_SIZE and 0 <= y < BOARD_SIZE:
                board[y][x] = max(board[y][x], value)

        return board

    def _has_class(self, selector: str, class_name: str) -> bool:
        try:
            return bool(
                self.driver.execute_script(
                    """
                    const el = document.querySelector(arguments[0]);
                    if (!el) return false;
                    return el.classList.contains(arguments[1]);
                    """,
                    selector,
                    class_name,
                )
            )
        except Exception:
            return False

    def get_state(self) -> Dict:
        last_error = None

        for _ in range(STATE_RETRIES):
            try:
                state = self._read_state_from_local_storage()
                if state is None:
                    state = {
                        "board": self._read_board_from_dom(),
                        "score": None,
                        "points": None,
                        "won": self._has_class(".game-message", "game-won"),
                        "over": self._has_class(".game-message", "game-over"),
                        "keep_playing": False,
                    }

                # Protect against bogus all-zero DOM snapshots.
                if is_all_zero_board(state["board"]) and self.last_good_state is not None:
                    if state.get("over", False):
                        # Preserve the last nonzero board but mark it terminal.
                        preserved = dict(self.last_good_state)
                        preserved["over"] = True
                        return preserved
                    time.sleep(STATE_RETRY_SLEEP)
                    continue

                self.last_good_state = state
                return state

            except (StaleElementReferenceException, JavascriptException, WebDriverException) as e:
                last_error = e
                time.sleep(STATE_RETRY_SLEEP)

        if self.last_good_state is not None:
            return self.last_good_state

        if last_error is not None:
            raise last_error

        raise RuntimeError("Failed to read game state.")

    def keep_playing_if_needed(self, state: Dict) -> None:
        if state["won"] and not state["keep_playing"]:
            try:
                button = self.wait.until(
                    EC.element_to_be_clickable((By.CSS_SELECTOR, ".keep-playing-button"))
                )
                button.click()
                time.sleep(0.08)
            except TimeoutException:
                pass

    def focus_game(self) -> None:
        try:
            html = self.driver.find_element(By.TAG_NAME, "html")
            html.click()
        except Exception:
            pass

    def send_move(self, move: str, previous_board: List[List[int]]) -> Dict:
        self.focus_game()
        try:
            html = self.driver.find_element(By.TAG_NAME, "html")
        except InvalidSessionIdException:
            raise
        before = board_to_tuple(previous_board)

        html.send_keys(KEY_BY_MOVE[move])

        deadline = time.time() + SEND_MOVE_TIMEOUT
        latest_state: Optional[Dict] = None

        while time.time() < deadline:
            time.sleep(POLL_INTERVAL)
            try:
                latest_state = self.get_state()
            except (StaleElementReferenceException, JavascriptException, WebDriverException):
                continue

            if board_to_tuple(latest_state["board"]) != before:
                break
            if latest_state.get("over"):
                break

        time.sleep(MOVE_DELAY)
        return self.get_state()


# =========================
# Main autoplay loop
# =========================

def play_one_game(
    browser: "Cupcake2048Browser",
    bot: DangerAwareCornerBot,
    logger: RunLogger,
) -> Dict:
    """Play one complete game. Returns a summary dict with max_tile and moves."""
    milestones_seen: set = set()
    move_count = 0
    current_max = 0

    while True:
        try:
            state = browser.get_state()
            browser.keep_playing_if_needed(state)
        except InvalidSessionIdException:
            print("Browser session lost. Ending game.")
            return {"max_tile": current_max, "moves": move_count}

        board = state["board"]
        valid_moves = BoardSimulator.valid_moves(board)
        position_danger = bot.is_danger_state(board)
        position_features = bot.feature_breakdown(board)

        print(f"\nMove {move_count}")
        print_board(board)

        logger.log_event({
            "type": "position",
            "move_number": move_count,
            "board": board,
            "danger_mode": position_danger,
            **position_features,
        })

        current_max = max_tile(board)
        if (
            SAVE_SCREENSHOTS_AT_MILESTONES
            and current_max in MILESTONES
            and current_max not in milestones_seen
        ):
            milestones_seen.add(current_max)
            logger.save_screenshot(browser.driver, f"milestone_{current_max}_move_{move_count}")

        if state["over"] or not valid_moves:
            print("Game over.")
            print(f"Moves played: {move_count}")
            print(f"Max tile reached: {current_max}")
            logger.log_event({
                "type": "terminal",
                "move_number": move_count,
                "board": board,
                "danger_mode": position_danger,
                **position_features,
            })
            break

        ranked_moves, info = bot.choose_moves_ranked(board)

        logger.log_event({
            "type": "decision",
            "move_number": move_count,
            "board": board,
            "danger_mode": bool(info["danger"]),
            "search_depth": int(info["depth"]),
            "time_limit": info["time_limit"],
            "ranked_moves": [{"move": m, "score": s} for m, s in ranked_moves],
            **position_features,
        })

        if not ranked_moves:
            print("No valid move found.")
            break

        if PRINT_SEARCH_INFO:
            print(
                f"Danger mode: {bool(info['danger'])} | "
                f"depth: {int(info['depth'])} | "
                f"time limit: {info['time_limit']:.2f}s"
            )

        if PRINT_MOVE_SCORES:
            pretty_scores = ", ".join(f"{m}: {s:.2f}" for m, s in ranked_moves)
            print(f"Ranked moves: {pretty_scores}")

        moved = False

        for move, score in ranked_moves:
            print(f"Trying move: {move} ({score:.2f})")
            try:
                new_state = browser.send_move(move, board)
            except InvalidSessionIdException:
                print("Browser session lost. Ending game.")
                return {"max_tile": current_max, "moves": move_count}

            if board_to_tuple(new_state["board"]) != board_to_tuple(board):
                moved = True
                move_count += 1
                bot.recent_boards.append(board_to_tuple(new_state["board"]))
                bot.recent_moves.append(move)

                new_features = bot.feature_breakdown(new_state["board"])
                logger.log_event({
                    "type": "move",
                    "move_number": move_count,
                    "chosen_move": move,
                    "danger_mode": bool(info["danger"]),
                    "result_board": new_state["board"],
                    **new_features,
                })
                break

            print(f"Move '{move}' did not change browser board, trying next best move.")

        if not moved:
            print("None of the ranked moves changed the browser board. Stopping.")
            logger.log_event({
                "type": "stopped_no_move",
                "move_number": move_count,
                "board": board,
                "danger_mode": bool(info["danger"]),
                **position_features,
            })
            break

    return {"max_tile": current_max, "moves": move_count}


def autoplay() -> None:
    browser = Cupcake2048Browser(browser=BROWSER, headless=HEADLESS)
    all_results: List[Dict] = []

    try:
        browser.open()

        for game_num in range(NUM_GAMES):
            if game_num == 0 and RESET_ON_START:
                browser.reset_game()
            elif game_num > 0:
                browser.reset_game()

            bot = DangerAwareCornerBot(
                max_depth=BASE_MAX_DEPTH,
                time_limit=BASE_TIME_LIMIT_PER_MOVE,
            )
            logger = RunLogger(enabled=SAVE_RUN_LOGS, base_dir=LOG_DIR)

            if NUM_GAMES > 1:
                print(f"\n{'='*40}")
                print(f"Game {game_num + 1} of {NUM_GAMES}")
                print(f"{'='*40}")

            result = play_one_game(browser, bot, logger)
            logger.save_summary()
            all_results.append(result)

            if NUM_GAMES > 1:
                print(f"Game {game_num + 1} result: max tile {result['max_tile']}, moves {result['moves']}")

        if NUM_GAMES > 1:
            tiles = [r["max_tile"] for r in all_results]
            moves = [r["moves"] for r in all_results]
            print(f"\n{'='*40}")
            print(f"Aggregate over {NUM_GAMES} games")
            print(f"  Max tile  — best: {max(tiles)}, worst: {min(tiles)}, mean: {sum(tiles)/len(tiles):.0f}")
            print(f"  Moves     — best: {max(moves)}, worst: {min(moves)}, mean: {sum(moves)/len(moves):.0f}")
            print(f"{'='*40}")

    finally:
        if HOLD_BROWSER_OPEN_AT_END:
            try:
                input("Press Enter to close the browser...")
            except EOFError:
                pass
        browser.close()


if __name__ == "__main__":
    try:
        autoplay()
    except Exception:
        traceback.print_exc()
