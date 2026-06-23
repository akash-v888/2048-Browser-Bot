<!--
portfolio-project
title: 2048 Cupcakes Bot
description: An automated bot that plays the 2048-Cupcakes browser game using iterative-deepening expectimax search with a multi-component heuristic evaluation function.
tech: Python, Selenium, Chrome WebDriver
image: https://raw.githubusercontent.com/akash-v888/2048-Browser-Bot/main/screenshots/milestone_1024.png
-->

2048 Cupcakes Bot
=================

This is an automated bot that plays the 2048-Cupcakes variant at https://0x0800.github.io/2048-CUPCAKES/. It uses Selenium to drive a real browser, reads the game state from localStorage, and sends arrow key inputs to play. The algorithm is an iterative-deepening expectimax search with a multi-component heuristic evaluation function.


How to Run
----------

Requirements: Python 3.9+, Google Chrome or Safari, and the following packages:

    pip install selenium

If using Chrome, you also need a matching chromedriver binary. Set the CHROMEDRIVER environment variable to its path, or put it on your PATH. For Safari, Remote Automation must be enabled in Safari > Develop > Allow Remote Automation.

To start a game:

    python cupcake_2048.py

The bot opens a browser window, loads the game URL, resets the board, and plays automatically until the game ends. At the end it waits for you to press Enter before closing the browser, so you can review the final board state.


Configuration
-------------

All tunable parameters are at the top of cupcake_2048.py. The most important ones:

BROWSER — "safari" or "chrome". Safari is the default.

HEADLESS — set to True for Chrome to run without a visible window. Safari does not support headless.

BASE_MAX_DEPTH — the maximum search depth the bot attempts. Defaults to 7. Higher values make the bot stronger but slower per move. The bot automatically adjusts this up or down based on board complexity (see adaptive search below).

BASE_TIME_LIMIT_PER_MOVE — how many seconds the bot is allowed to think per move. Defaults to 0.50. The bot uses iterative deepening and stops when this budget is spent.

NUM_GAMES — set this above 1 to play multiple games in a single session. After all games finish the bot prints aggregate stats (best/worst/mean max tile and move counts).

RESET_ON_START — if True, clears localStorage and refreshes the page before the first game. Always True for games after the first when NUM_GAMES > 1.

SAVE_RUN_LOGS — writes a timestamped directory under cupcake_runs/ for each game containing an events.jsonl log and a summary.json. Useful for offline analysis.

SAVE_SCREENSHOTS_AT_MILESTONES — if True, saves a PNG screenshot whenever the bot first reaches 512, 1024, 2048, or 4096.

PRINT_MOVE_SCORES / PRINT_SEARCH_INFO — control how much the bot prints during play.


Algorithm Overview
------------------

The bot uses expectimax search, which is the standard algorithm for 2048 because the game alternates between the player choosing a move and the game placing a random tile. Unlike minimax, expectimax models the tile-spawning step as a chance node that takes the probability-weighted average over possible outcomes rather than assuming worst-case placement.

The search is structured as follows. When it is the player's turn (a "max node"), the bot considers all valid moves, applies each one to the board, and recurses. It picks the move with the highest expected value. When it is the game's turn (a "chance node"), the bot considers each empty cell as a possible spawn location and each of the two possible tile values (2 with 90% probability, 4 with 10%). It computes the weighted average expected value over those possibilities.

The bot runs iterative deepening: it starts with a shallow search (depth 2) and repeatedly increases depth, updating its move ranking each iteration, until the time budget is exhausted. This means it always has a valid answer ready even if time runs out early, and deeper searches refine the ranking progressively.

Move ordering matters a lot for search efficiency. Before recursing at each node, the bot orders candidate moves by a fast heuristic score so the best-looking moves are explored first. Alpha-beta style pruning is not used here (expectimax does not naturally support it), but the ordering means the bot spends most of its budget on the most promising branches. Results from each depth iteration are cached in a dict keyed by (board state, depth, node type), and the cache is cleared between depth iterations to prevent stale results from a shallower search contaminating a deeper one.


Danger Detection and Adaptive Search
-------------------------------------

The bot tracks two "danger" levels at each position.

A position is a "danger state" if any of these are true: fewer than 3 empty cells, fewer than 3 valid moves, or the highest tile is not in the bottom-left corner (called the anchor). A danger state triggers extra search depth and a longer time budget.

A position is a "severe danger state" (a strict subset of danger states) if: 1 or fewer empty cells, 2 or fewer valid moves, or the anchor is broken AND there are 3 or fewer empties. In severe danger, the bot invokes rollout reranking.

The adaptive search budget is computed by compute_search_budget. Open boards with many empty cells get shallower, faster searches (up to 2 fewer depth levels, proportionally less time) because position quality is easier to estimate at low depth. Tight boards and anchor-broken positions get extra depth and time, up to a cap of base_depth + 3 and base_time + 0.28 seconds.


Rollout Tiebreaker
-------------------

In severe danger states, the bot cannot always trust expectimax alone because the search tree may not reach far enough ahead to see how different moves survive. To break ties between the top two ranked moves, it runs a small number of Monte Carlo rollouts.

A rollout starts by applying the candidate move to the current board. It then simulates several follow-up moves using the same greedy heuristic (always pick the move with the highest quick-score), randomly spawning a tile (90% chance of 2, 10% of 4) at a random empty cell after each move. After 8 steps the board is evaluated and the score is recorded. This is repeated 4 times per candidate move and averaged.

The final rollout-adjusted score is a weighted blend: 72% from the expectimax score and 28% from the rollout average. The two top candidates are re-ranked by this blended score, and the rest of the ranked list follows unchanged.

Rollouts are only triggered in severe danger to keep normal play fast. They are deliberately shallow (8 steps, 4 trials) because the main value is not accuracy but variance reduction — they help distinguish between moves that look similar by expectimax but diverge in practice over the next few turns.


Evaluation Function
-------------------

The evaluation function is what the bot uses to score any board state. It is computed at every leaf node of the search tree and also at any node where the time budget is exceeded. The function is a weighted sum of several components:

Empty cells (weight 330 per cell). More empty cells means more options on future turns. This is one of the strongest signals — a full board is nearly always close to game over.

Merge potential (weight 100 per adjacent pair). Counts adjacent tile pairs with equal values. More potential merges means the next few moves can reduce crowding.

Max tile (weight 180 * log2 of the highest tile). Rewards reaching higher tiles. The log2 scaling means each doubling of the max tile adds the same fixed bonus rather than exponentially growing.

Snake score (weight 0.0035 per unit). The bot prefers tiles to be arranged in a "snake" pattern starting from the bottom-left corner: row 3 is read left to right, row 2 right to left, row 1 left to right, row 0 right to left. Each cell has a pre-assigned weight that is exponentially larger near the bottom-left, so placing bigger tiles there earns disproportionately higher scores. For a cell in the bottom-left corner the weight is 65,536; for the top-right it is 2. The snake score sums (log2(tile) * cell_weight) over all occupied cells.

Monotonicity score (weight 35 per unit). For each row and each column the bot computes how non-monotonic it is in each of the two possible directions (increasing vs decreasing). It takes the minimum penalty (the better direction) and sums across all 8 lines. A perfectly monotonic board in any direction scores 0; disordered boards score negative. The snake layout is naturally compatible with this metric because alternating row directions are each independently monotonic.

Edge chain bonus (weight 150 per unit). The bottom row and left column get a separate check: adjacent tiles should be non-increasing along each edge. When a pair is non-increasing the bonus grows with the size of the gap; when it is increasing the bonus becomes a penalty. This rewards well-packed edges and strongly discourages placing a small tile between two large ones.

Smoothness penalty (weight 10 per unit). For each cell, the bot finds the nearest non-empty neighbor in each of the four directions (skipping over zeros) and accumulates the absolute log2-difference. Smaller differences mean tiles of similar size are near each other, which makes merges easier in upcoming turns.

Path monotonic penalty (weight 75 per unit). The 16 cells of the snake path should have strictly decreasing values from start (bottom-left) to end (top-left). This penalty accumulates whenever a tile along the path is larger than its predecessor in path order. It is conceptually similar to the monotonicity score but specific to the snake ordering rather than row/column directions.

Corner penalty (weight 1500 per unit). If the highest tile is not in the bottom-left corner, this penalty is the Manhattan distance from the corner to the tile's actual position, plus 1. It is very heavily weighted because losing the corner is one of the most dangerous things that can happen in 2048.

Dead-end penalty (weight 420 per unit). If fewer than 3 valid moves remain the bot applies a penalty of (3 - valid_move_count). Having only one or two valid moves is a strong predictor of imminent game over.

Crowding penalty (weight 120 per unit). A smaller additional penalty for boards that are both very full (fewer than 4 empty cells) and very constrained (fewer than 3 valid moves). It provides a gentler gradient signal as the board fills up, before the harder dead-end penalty kicks in.

Top-tile structure penalty (weight 260 per unit). The four highest-valued tiles should occupy consecutive positions along the snake path, in the correct order. If the top tile is not in the corner there is an immediate penalty. For each of the top four tiles, if its position in the snake path is earlier (closer to the corner) than the next-smaller tile, a penalty is applied proportional to how far out of order it is. This discourages high-value tiles from clustering in the wrong region of the board.

All negative components (monotonicity, path penalty, smoothness, corner, dead-end, crowding, structure) are additive because they either return negative numbers multiplied by a positive weight, or positive numbers subtracted. The result is a single float where higher values mean better board positions.


Repetition and Cycle Avoidance
--------------------------------

To prevent the bot from oscillating between two moves indefinitely, it maintains a rolling window of the 16 most recent board states and move choices. Before committing to a move, its quick-score is penalized by 500 points for each time the resulting board state has appeared in that recent window, and by 220 points if the move creates a left-right or up-down oscillation against the immediately preceding move.

These penalties only affect the initial move ordering and the quick-score used for move ordering inside the search tree. They do not affect the deeper expectimax evaluations, which see the board state alone. The intent is to break out of obvious loops quickly without overfitting the deeper search to current context.


Logging
--------

When SAVE_RUN_LOGS is True, each game creates a subdirectory under cupcake_runs/ named by the current timestamp (including milliseconds). Inside that directory:

events.jsonl contains one JSON object per line recording every event during the game. Event types are "position" (the board state at the start of each turn), "decision" (the ranked move list chosen by the bot), "move" (the move actually executed and the resulting board), and "terminal" or "stopped_no_move" at the end of the game. Every event includes the full feature breakdown (all heuristic component values) so you can see exactly why the bot valued each position the way it did.

summary.json contains aggregate statistics: total moves played, the highest tile seen during the game, and the number of moves made while in danger state. The danger count only counts actual executed moves ("move" events), not position evaluations.


Strategy Notes
--------------

The bot plays a bottom-left corner strategy. The highest tile should always be at position (3, 0), the bottom-left cell. Moves strongly prefer "left" and "down" (direction_bias values of +90 and +70) and penalize "right" and "up" (-120 and -25). This keeps action concentrated near the anchor corner.

When the anchor is maintained and the board has a clean snake pattern, the bot tends to play efficiently at depth 5-7. When the corner is broken or the board is very full, depth rises to 8-10 and time per move extends, since these positions require looking further ahead to find a recovery path.

The primary failure mode is when the second row (row 2) fills with mismatched tiles while the bottom row is being packed. Once the second row is locked with no merge opportunities, every "down" move becomes impossible and the bot loses flexibility. The monotonicity score and path penalty both try to discourage this outcome, but recovery from a fully locked second row is often not possible without a lucky tile spawn.
