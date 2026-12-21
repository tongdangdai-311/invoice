"""Lines the scraper prints that the web app watches for (to show and hide the sign-in prompt).
Kept apart from app/scraper.py so the web app can start without Playwright installed:
the live site (Vercel) doesn't scrape, so it doesn't ship Playwright."""
SIGN_IN_NEEDED = "Please sign in using the browser window (waiting up to 5 minutes)..."
SIGNED_IN = "Signed in."
