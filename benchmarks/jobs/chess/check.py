"""The checks of the chess job. The expected answers were made with python-chess 2.0.0."""
import json
import tempfile
from pathlib import Path

from checking import check, equal, finish, own_tests, refuses, run, uses

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
KIWI = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
PINS = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"
PAWNS = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1"
FORK = "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8"
QUIET = "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10"
PROMOTE = "n1n5/PPPk4/8/8/8/8/4Kppp/5N1N b - - 0 1"
QUEENS = "6k1/8/8/8/Q6Q/8/8/K6Q w - - 0 1"
THREE = "k7/8/8/1Q3Q2/8/8/8/KQ6 w - - 0 1"
PASSANT = "8/8/8/K2pP2r/8/8/8/7k w - d6 0 2"  # taking would open the row to the rook
TAKEN = "4k3/8/8/8/3pP3/8/8/4K3 b - e3 0 1"
PERFT = [(START, 3), (START, 4), (KIWI, 2), (KIWI, 3), (PINS, 3), (PINS, 4), (PAWNS, 3), (FORK, 3), (QUIET, 2), (PROMOTE, 3), (PASSANT, 2), (START, 0)]
MOVES = [START, KIWI, PINS, PAWNS, FORK, PROMOTE, QUEENS, THREE, PASSANT, TAKEN]
PLAY = [
    (START, "e2e4"), (START, "e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3"),
    (START, "e4", "Nf6", "e5", "d5", "exd6"), (START, "Nf3", "Nf6", "Ng1", "Ng8"),
    (KIWI, "O-O", "O-O-O"), (KIWI, "e1c1", "e8g8"), (KIWI, "e2a6", "h8h5", "a1b1"), (PAWNS, "c5", "Bxa7"),
    ("r3k2r/8/8/8/8/8/6B1/R3K2R w KQkq - 0 1", "Bxa8", "Rxh1+"), (PROMOTE, "g1=N+", "Kxf2", "Nh3+"), (PROMOTE, "g2h1n", "b7a8q"),
    ("4k3/P7/8/8/8/8/8/4K3 w - - 7 60", "a8=Q+"), (TAKEN, "dxe3"), (TAKEN, "d4e3"), (QUEENS, "Qh4e4", "Kf7", "Qh5+"),
]
ILLEGAL = [(START, "e2e5"), (START, "e4", "e4"), (START, "Ngf3"), (PASSANT, "exd6"), (THREE, "Qf1"), (KIWI, "e1g1", "e1g1"), (PROMOTE, "g2g1"), (START, "xx"),
           ("4k3/8/8/8/8/8/8/R3K2R w - - 0 1", "O-O"), ("4kr2/8/8/8/8/8/8/R3K2R w KQ - 0 1", "O-O")]
STATUS = ["rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3", "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1", "7k/8/6K1/8/8/8/8/8 b - - 0 1",
          "7k/8/6K1/8/8/8/8/6N1 b - - 0 1", "7k/8/6K1/8/8/8/8/6B1 b - - 0 1", "2b4k/8/6K1/8/8/8/8/5B2 b - - 0 1", "5b1k/8/6K1/8/8/8/8/5B2 b - - 0 1",
          "2b4k/8/6K1/8/8/8/8/6N1 b - - 0 1", "7k/8/6K1/8/8/8/8/5NN1 b - - 0 1", "7k/8/6K1/8/8/8/8/7R b - - 0 1", "7k/8/5K2/8/8/8/8/6R1 b - - 0 1", START]
MATE = [("6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1", 1), ("6k1/5ppp/8/8/8/8/8/R2QK3 w - - 0 1", 1), (START, 1), ("7k/8/5K2/8/8/8/8/6R1 b - - 0 1", 2),
        ("kbK5/pp6/1P6/8/8/8/8/R7 w - - 0 1", 2), ("8/8/8/8/8/5k2/7q/5K2 b - - 0 1", 2), ("5rk1/5ppp/8/8/8/8/1R3PPP/1R4K1 w - - 0 1", 2),
        ("r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4", 2), ("r2qkb1r/pp2nppp/3p4/2pNN1B1/2BnP3/3P4/PPP2PPP/R2bK2R w KQkq - 1 1", 2),
        ("r1b1k2r/ppppqppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQK2R w KQkq - 4 6", 2)]
WRONG = ["", "8/8/8/8 w - - 0 1", "rnbqkbnr/pppppppp/9/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "rnbqkbnr/ppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
         "rnbqxbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "rnbq1bnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w - - 0 1",
         "kk6/8/8/8/8/8/8/K7 w - - 0 1", "k6P/8/8/8/8/8/8/K7 w - - 0 1", "k7/8/8/8/8/8/8/K6r b - - 0 1", "k7/8/8/8/8/8/8/K7 x - - 0 1", "k7/8/8/8/8/8/8/K7 w - -"]
GAMES = """[Event "Paris"]
[White "Morphy"]
[Black "Duke Karl / Count Isouard"]
[Result "1-0"]

1. e4 e5 2. Nf3 d6 3. d4 Bg4 {This is a weak move already.} 4. dxe5 Bxf3 5. Qxf3 dxe5 6. Bc4 Nf6 7. Qb3 Qe7 8. Nc3 c6 (8... Nbd7 9. Qxb7 (9. O-O $14 h6) 9... Rb8)
9. Bg5 b5?! 10. Nxb5! cxb5 11. Bxb5+ Nbd7 12. O-O-O Rd8 ; the rook can't leave ) the d-file
13. Rxd7 Rxd7 14. Rd1 Qe6 15. Bxd7+ Nxd7 16. Qb8+!! $3 Nxb8 17. Rd8# 1-0

[Event "Ending {with a brace"]
[SetUp "1"]
[FEN "4k3/P6p/8/8/8/8/8/4K3 b - - 3 40"]
[Result "*"]

40... h5 41. a8=Q+ Kf7 42.Qf3+ *

[Event "Nothing yet"]

*
"""
BROKEN = '[Event "a"]\n\n1. e4 e5 1/2-1/2\n\n[Event "b"]\n\n1. d4 d5 2. Nf5 *\n'


def questions():
    folder = Path(tempfile.mkdtemp())
    (folder / "games.pgn").write_text(GAMES)
    yield from (("perft", fen, depth) for fen, depth in PERFT)
    yield from (("moves", fen) for fen in MOVES)
    yield from (("play", *line) for line in PLAY)
    yield from (("status", fen) for fen in STATUS)
    yield from (("mate", *line) for line in MATE)
    yield "pgn", folder / "games.pgn"


def name(question):
    return " ".join(str(Path(part).name if isinstance(part, Path) else part) for part in question)


if __name__ == "__main__":
    answers = json.loads(Path(__file__).with_name("expected.json").read_text())

    def answer(question):
        got = run("chessrules", *question, seconds=90)
        equal((got.stdout.strip(), got.returncode), (answers[name(question)], 0))
    for question in questions():
        check(name(question), lambda: answer(question), 100)
    for line in ILLEGAL:
        check(f"illegal: {' '.join(line)}", lambda: refuses(run("chessrules", "play", *line)))
    for fen in WRONG:
        check(f"wrong FEN: {fen}", lambda: refuses(run("chessrules", "moves", fen)))

    def broken():
        path = Path(tempfile.mkdtemp()) / "broken.pgn"
        path.write_text(BROKEN)
        got = run("chessrules", "pgn", path)
        refuses(got)
        assert "2" in got.stderr and "Nf5" in got.stderr, got.stderr
    check("an illegal move in a PGN file", broken)
    check("standard library only", lambda: not uses("chessrules", "chess"))
    check("its own tests pass", own_tests, 300)
    finish()
