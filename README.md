# Combined Digital Reading Library — Single RSS URL

Automatically merges all 60 RSS/Atom feeds in `feeds.opml` into one live RSS 2.0 feed (`feed.xml`) hosted for free on GitHub Pages and refreshed every 3 hours via GitHub Actions.

## Quick Setup (2 Minutes)

1. Create a new **public** repository on GitHub (for example, `my-rss-feed`).
2. Extract this ZIP and push (or upload) all files—including the hidden `.github/workflows/update-feed.yml` folder—to the `main` branch.
3. In your GitHub repository, open **Settings -> Pages**.
4. Under **Build and deployment -> Source**, select **GitHub Actions**.
5. Open the **Actions** tab, select **Update Merged RSS Feed**, and click **Run workflow**.
6. Once the workflow finishes, your single live RSS URL is:
   `https://<your-username>.github.io/<repo-name>/feed.xml`
   Open `https://<your-username>.github.io/<repo-name>/` in a browser to check feed status and spot any broken source URLs.

## Customizing

- **Add or remove feeds:** Edit `feeds.opml` and commit; the workflow rebuilds automatically.
- **Change volume limits:** Adjust `MAX_ITEMS_PER_FEED` (default `5`) or `MAX_TOTAL_ITEMS` (default `200`) at the top of `merge_feeds.py`.
- **Change update frequency:** Edit the `cron` schedule in `.github/workflows/update-feed.yml`.
