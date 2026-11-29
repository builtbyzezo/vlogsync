# Phase 4 YouTube qualification candidate

Version 1.4.0-rc1 is isolated from the stable 1.3.3 installation. No OAuth grant or video ID is included in this worktree. The GitHub release is gated on qualification.

## Local workflow

The Export view discovers MP4s in Edited Videos and offers exact stem matching for JPEG and PNG thumbnails, including a trailing Thumbnail label. Ambiguous matches require selection. It offers reusable defaults and per-video metadata overrides. Titles default to the finished filename without its extension. Affirm the intended audience and synthetic-media disclosure before authorizing. Batch review seals the filenames, source SHA-256, metadata, thumbnail choices, channel ID and proposed local publication dates.

Uploading sends private metadata with subscriber notifications disabled and no publication date. A separate reviewed action schedules or reschedules a processed, channel-owned, private video with a confirmed ID. Only explicit public schedule approval and operator confirmation of YouTube Studio checks permit writing a future publication time. Backdating, near-term publication, conflicting channel days and status drift hold the operation. IANA time zones govern one local-day slot per video. Ambiguous or nonexistent times during DST changes require review.

Windows current-user DPAPI protects OAuth credentials and session URLs in local application data. A Windows lock prevents overlapping workers using the same queue. A submitted file's SHA-256 plus the channel pin is its durable identity. After lost responses, the worker queries the resumable byte range, or reconciles the unique recovery tag and verified video ID. A genuinely uncertain session holds for Studio review. It never starts another upload on that assumption. A definite quota rejection can be resumed safely after the service limit resets. The channel upload limit and Google Cloud project quota are separate. YouTube does not provide a local SHA-256 readback for inserted videos. File hashes protect local identity, and the service returns the upload ID and processing result.

## Desktop authorization

Use an existing YouTube-enabled Google Cloud project with an OAuth Desktop client wherever possible. Only set up a new project or client if none exists. YouTube Data API v3 must already be enabled for the chosen project. Use the Desktop JSON supplied to the operator. Leave it outside the repo, release package and shared workspace. Run the candidate's interface/youtube_publish.py connect command with that file and the exact channel ID. The app opens Google's consent screen and verifies channels.list mine before securing the grant. Upload qualification uses youtube.upload plus youtube.readonly. Request youtube.force-ssl later, only for videos.update, via the --scheduling flag. Refresh normally is silent. On an expired or revoked grant, use --reauthorize for the same channel without clearing queue records. External consent projects in Testing can issue seven-day refresh tokens.

For qualification without activating an installed candidate, the review-private command takes the existing Edited Videos directory, an operator-reviewed batch JSON and the path to ffprobe. The output contains the sealed review key. approve-private takes that key and the exact UPLOAD PRIVATE phrase only after separate instruction authorizing that particular media. Neither command activates a public schedule. Use the status command or local progress.json to observe the worker.

## Studio checks and release gates

YouTube's general processing details are not a full copyright or suitability clearance. Verify copyright, rights, processing and visibility in Studio before using the public scheduling review. The channel uploads playlist is inventoried for existing visible scheduled videos and recovery tags. A stale or incomplete API inventory holds. Studio remains authoritative for content not returned by the authorized API and for schedules changed concurrently by another operator.

Qualification needs a successful, separately authorized private upload on the pinned channel, independent lookup of the resulting ID with private visibility and no publishAt, and confirmation of processing and duplicate-safe recovery. Public scheduling requires separate authorization and is not part of the Vlog 142 private test. The November 2026 documentation indicates that the former unverified-project private-only default restriction was removed. Explicit private metadata is still mandatory here.

Official references
- https://developers.google.com/identity/protocols/oauth2/native-app
- https://developers.google.com/identity/protocols/oauth2
- https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol
- https://developers.google.com/youtube/data/reference/rest/v3/videos/insert
- https://developers.google.com/youtube/data/reference/rest/v3/videos/update
- https://developers.google.com/youtube/data/reference/rest/v3/videos
- https://developers.google.com/youtube/data/reference/rest/v3/thumbnails/set
- https://developers.google.com/youtube/data/guides/quota_and_compliance_audits
