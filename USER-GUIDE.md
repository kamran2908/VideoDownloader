# Video Downloader - How to use

## Install
1. Download **VideoDownloader-Setup.exe** and double-click it.
2. Windows may show a blue box: **"Windows protected your PC"**. This is normal for new apps.
   Click **More info**, then **Run anyway**.
3. Press Next until it finishes. You'll get a shortcut on your desktop.
4. The first time you open the app, read the short notice and tick **I understand**.

## Download a video
1. Copy the video link from your browser.
2. In the app, press **Paste** (or paste into the link box). After a moment a **preview** with the picture and title appears.
3. Choose the **Quality**. Each choice shows its **file size** (for example `1080p60 · ~215 MB`), so you can check before downloading. Pick **Audio only (MP3)** for music. Downloads go to your Downloads folder by default.
4. Press **ADD TO QUEUE** (or press Enter). The download starts by itself.

The window is arranged in numbered steps: **01 Source** (the link and its preview), **02 Format** (video or GIF, and the quality), **03 Save to** (the folder, an optional file name of your own, and the whole-playlist box) and **04 Access** (the platform and **Browser login**). Everything is visible. Nothing is hidden behind menus.

You can keep adding more links. Videos download **one at a time, in order**, and each has its own progress bar.

## Quality and file types
- **Best available** gives the sharpest picture the video offers, up to 4K when it exists.
- Under **Quality** there is a **File type** switch:
  - **Auto** (the default) keeps the video's own type, at the best quality. Most videos come out as .mp4; some come out as .mkv.
  - **MP4** is best for sharing. It plays everywhere, including WhatsApp. If a video only exists in a format that needs .mkv,
    the app converts it to .mp4 for you after downloading.
  - **MKV** is always saved as .mkv at the best quality. Some apps, like WhatsApp, can't play .mkv properly.
  If a .mkv doesn't play, open it with the free **VLC** player. Very high resolutions (1440p and 4K) are always .mkv.
- Each quality in the list also shows the **file type** you will get, for example `1080p  ·  MP4  ·  ~7.1 MB`. If it says `MKV → MP4`, the video is an MKV and will be converted to MP4 after downloading (because you chose MP4). A line below the File type switch explains it in words.
- Sizes are estimates (marked with ~). The real file can differ a little.

## Instagram and Facebook
Paste the link of a reel, post or video as usual. The app shows the picture and the **file size of every quality**, and **Best available** is the highest one the post offers.
- If the site says it wants you signed in (this is common on Instagram, and for some Facebook videos), sign in to the site in **Firefox**, then pick **Firefox** under **Browser login** and press **Retry**.
- If the site answers slowly or says "too many requests", the app waits a few seconds and tries again by itself before showing **Failed**.
- Private accounts and private groups can't be downloaded.

## GIFs
Next to **Quality** there is a **Save as** switch: **Video** or **GIF**.

**Save a GIF that already exists** (Giphy, Tenor, or a direct link ending in `.gif`):
- Paste the link. The app switches to **GIF** by itself and offers **Original GIF**, which saves the file exactly as the site has it.
- Choose **Video** instead to get the small looping MP4, which is usually much smaller and sharper than the GIF.

**Turn any video into a GIF** (YouTube, X, Reddit, ...):
1. Paste the link and choose **GIF**.
2. Pick a size: **Small** (320 px), **Medium** (480 px) or **Large** (640 px). Bigger means a bigger file.
3. For a long video, type where the clip starts and ends in **From** and **To**, like `1:05` and `1:10`. A GIF can be up to **30 seconds**.
   Short clips (for example GIFs from X) need no times.
4. Press **Add to queue**. A rough size guess is shown first. GIFs vary a lot, so treat it as a guess.

Good to know: GIFs have no sound, are limited to 256 colours, and get big quickly. They never come out larger than the original picture.

## Videos from X (Twitter)
- Paste the link of the post itself (`x.com/name/status/...`). If the video is in a quoted post or a reply, use that post's link.
- Files are named like `Name - post text [id].mp4`, so two posts never overwrite each other.
- The app picks the sharpest version X offers. After a download the card shows the real size, for example
  `Done · 1280x720 · ...`. X itself stores most videos at 720p (some at 1080p), so that is the top quality available.
  The app can't add detail that isn't in the original.
- If one way of downloading fails, the app automatically tries other ways before it gives up.

## The Queue
- **Cancel** stops a video. **Retry** tries again if something failed.
- **Show file** opens the folder with the finished video selected.
- **Remove** takes it off the list, and **Clear finished** tidies the whole list. Your videos are never deleted.

## The History tab
Every finished download is listed here with its date. Press **Show file** to find it again.

## Updating the app
When a new version is out, a blue bar appears at the top: **Version X is available**.
Press **Update now**. The app downloads the update, installs it by itself, and opens again. Your settings and history are kept.
Wait until your downloads finish first. **Later** hides the bar until you next open the app.
To look for a new version yourself, press **Check for updates** at the bottom. It tells you if you already have the latest one.

## Colours and movement
The colours mean something: **yellow** is what you've selected, **orange** is the main action, **blue** means working, **mint** means done or ready,
**coral** means failed, and **lilac** means waiting. The stripes in a progress bar move while a download runs, new items slide into the queue,
and buttons change colour when you point at them.

## Light and dark theme
Use the **System / Light / Dark** switch in the top right corner.

## If something goes wrong
- **Update downloader** (bottom right): updates the hidden download engine, not the app. Press it first when a download that used to work fails. YouTube and X change often and this fixes most problems. The app also does it by itself every time it starts.
- **"Needs you to be signed in" (age-restricted or sensitive posts, some Instagram or Facebook videos):**
  sign in to the site in **Firefox**, then choose **firefox** under **Browser login** (step **04 Access**) and press **Retry** on the card.
  Chrome and Edge often can't share their login with other programs, so Firefox works best.
  Another way: pick **cookies.txt file...** under Browser login (step **04 Access**) and choose a cookies file exported from your browser
  (for example with the free "Get cookies.txt LOCALLY" extension). Treat that file like a password.
- **Anything else that fails:** press **Copy error** on the card and send the text to the person who made the app.
  It contains the exact reason and the version numbers they need.
- **"Couldn't reach the site":** check your internet connection.
- **Video not available:** it may be private, removed or blocked in your country.

## Please
Only download videos you own, that are free to use, or that you have permission to save.