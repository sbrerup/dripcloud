# Video board

A board for the ideas and research behind the GrumpyPsion videos, from idea to produced:
`https://video-board.turtle-vector.ts.net`, on the tailnet only.

- `index.html` is the page and `server.py` the store behind it. Both run as they are from
  a ConfigMap on the official Python image, so there is nothing to build.
- The page opens on what waits for Sebastian, one card at a time. The videos in progress and
  the research that was kept have their own views. Discarding hides a card, it never deletes it.
- A card can carry one picture, such as a meme to use. It is kept in the same store, up to
  about 190 kB.
- The data is one SQLite file on the claim `video-board-data`, which Argo CD never prunes.
- There is no sign-in: whoever can open the page can change the board. The network policy
  lets only the Tailscale proxy in and nothing out.
- Claude reads and writes the board from daedalus through the same API, which the top of
  `server.py` describes.

Try a change: `BOARD_DB=/tmp/board.db python3 server.py` serves it on port 8080.
Tests: `python -m unittest tests.test_video_board`.
