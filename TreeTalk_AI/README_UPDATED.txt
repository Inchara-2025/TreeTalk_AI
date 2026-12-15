# TreeTalk AI

## Run on Windows
1. Extract this ZIP.
2. Open PowerShell in the `TreeTalk_AI` folder (the folder containing `requirements.txt`).
3. Create/activate a virtual environment if desired:
   `python -m venv .venv`
   `.venv\\Scripts\\Activate.ps1`
4. Install dependencies:
   `python -m pip install -r requirements.txt`
5. Copy `.env.example` to `.env` and add your AI provider/key if you want AI features.
   Never share your `.env` or API key.
6. Start:
   `python -m uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000`
7. Open http://127.0.0.1:8000

## Included in this update
- Existing TreeTalk AI tree identification, multilingual tree chat, adoption and guardian
  management, one-minute test duration plus 1/3/6/12 month durations, weekly watering
  assignments, care tasks, proof verification, rewards, AI health observations, and
  completion thank-you letter / tree-history generation and retry logic are retained
  from the supplied project.
- Professional account dialog styling.
- Optional user profile editor after login: profile photo, display name, bio, location,
  education, occupation, skills and interests.
- Public/private profile setting and shareable public profile page.
- Public profile API never returns account email.
- Existing database is migrated with additive columns; no destructive reset is performed.

## Important implementation status
Adoption expiry, AI completion documents and the MP4 thank-you video renderer are all
integrated. The public profile feature is integrated and smoke-tested for signup, profile
update and public profile page.

## Profile privacy
All profile fields beyond required account name/email/password are optional. Profiles
are public by default but can be made private from My profile. The profile photo accepts
JPG, PNG or WEBP up to 5 MB. Contact details are intentionally not collected or exposed.

LATEST FIX (15 Nov 2026)
- Login/register dialog is now centered horizontally and vertically on desktop and mobile.
- Adoption completion now creates a thank-you letter and tree history from the guardian's actual adoption dates and verified care records.
- When an AI provider is configured, TreeTalk asks it to write the documents. If AI is unavailable or returns an unusable response, a factual template is generated so the guardian still receives a letter.
- Completed-adoption documents include a Download button that saves a text file.
- Only care tasks marked verified are included. If none were verified, the documents explicitly say that no verified care activities were recorded.
- Restart the backend after updating. The completion worker checks expired adoptions every 10 seconds.


DATABASE LINKING UPDATE (17 Nov 2026)
- MySQL is used when DB_HOST and DB_NAME are configured and the connection succeeds; SQLite remains the automatic fallback.
- Newly registered trees store created_by_user_id when the visitor is logged in.
- New adoptions store user_id when the guardian is logged in. Guardian names remain available for display, while user_id links the adoption to the registered account.
- Existing records are preserved. New relationship columns are nullable so older trees/adoptions continue to work. Older records are not automatically assigned to accounts based only on matching names, because names may not be unique.
- Care tasks remain linked to both tree_id and guardian_id; completion documents remain stored on the corresponding guardian/adoption record.
- Check the startup console for either '[TreeTalk] Database: MySQL' or '[TreeTalk] Database: SQLite (<data folder>/treetalk.db)'. If SQLite appears, verify MySQL service, credentials and DB_NAME in .env.

AI TREE THANK-YOU VIDEO
-----------------------
After an adoption expires and its thank-you letter is available, open that guardian's
Care Dashboard. Choose a tree personality (Friendly, Cheerful, Wise, Playful) and a
language (English, Kannada, Hindi, Tamil, Telugu, Malayalam, Marathi, Bengali), then select Generate
Tree Thank-You Video. The app renders an MP4 that lasts as long as the spoken narration, showing the
adopted tree's registered photograph with a slow zoom. Use the video player to watch it or Download MP4
to save it. FFmpeg must be installed and on PATH.

Voice narration uses Edge TTS when available (personality-specific neural voice
selection) and Google TTS as a fallback. These services require internet access.
Non-English narration is translated by the configured TreeTalk AI provider, so
Gemini (or Ollama) must be configured for the non-English languages.
If narration cannot be reached, the app still creates a 12-second photo-only MP4 and clearly
reports that narration is unavailable; retry after checking internet/TTS. Only
verified completed care activities are narrated. When no verified activities exist,
the video explicitly says so. The guardian's name and adoption dates are included in the spoken narration. Video files are saved in the data folder under uploads/tree_videos (see DATABASE_PERSISTENCE.txt).

Video testing performed during packaging: generated and probed a 30-second MP4
successfully with FFmpeg. The packaging environment could not reach external TTS,
so spoken narration and the non-English translation workflow still require testing
on a connected machine with the relevant AI provider configured.


PASSWORD RESET EMAIL SETUP
--------------------------
The login form includes a Forgot password flow. To send reset codes, add these settings to the project .env file:

SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your-email@gmail.com
SMTP_PASSWORD=your-16-character-app-password
SMTP_FROM=your-email@gmail.com

For Gmail, use an App Password (not your normal Gmail password) and enable 2-Step Verification. Reset codes expire after 10 minutes, allow up to 5 attempts, and are stored as hashes. The new password is stored in the database as a PBKDF2 hash, never as plain text.

MY TREES
--------
The My Trees page now loads trees registered by the signed-in account and trees adopted by that account. It no longer uses the browser's shared local tree list.


FIXES (11 Dec 2026, database / uploads review)
- Uploaded photos and videos are now saved in the same folder the server serves them from
  (see DATABASE_PERSISTENCE.txt). Previously new tree photos returned 404.
- Automatic thank-you video after an adoption ends no longer fails silently (missing import).
- Care dashboard now receives the weekly watering schedule; ended guardianships no longer appear in it.
- Old databases get every missing column added automatically (trees.height_m, age_years, age_basis,
  image_hash were previously not migrated).
- Voice diary supports Marathi and Bengali (it returned an error before).
- Tree Talk reply filter used a broken regular expression that could discard valid replies.
- Placeholder API keys (PASTE_YOUR_GEMINI_API_KEY_HERE) are treated as "not configured".
- Video length now matches the narration instead of cutting long narrations off.
