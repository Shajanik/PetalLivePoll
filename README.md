# PetalQuiz
FastAPI + MongoDB + vanilla HTML/CSS/JS, AI by Groq. Redis is optional.

## Run
1. Copy `.env.example` to `.env` and fill in `GROQ_API_KEY` and `JWT_SECRET`.
2. Make sure MongoDB is reachable at `MONGO_URL` (local: `docker run -d -p 27017:27017 mongo`, or a MongoDB Atlas URL).
3. `pip install -r requirements.txt`
4. `uvicorn main:app --reload`, then open http://localhost:8000

## Live rooms
Work out of the box. If `REDIS_URL` is set and reachable, Redis is used; otherwise the app
falls back to an in-memory store (fine for one server process; rooms reset on restart).
The terminal prints which one is active at startup.

To test: log in, click **Host live** on a quiz, then open the site in a second tab (or another
browser), enter the 6-digit code and a name, and click **Join room**.

## Review
Questions you answer wrong are saved and come back in **Review** (Leitner boxes: 0, 1, 3, 7, 14 days).
You must be logged in; if nothing was missed, Review shows "All caught up".
