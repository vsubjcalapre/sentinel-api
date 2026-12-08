# BioMap Leyte API

Backend application enforcing BioMap Leyte's privacy, consent, review, and reporting rules between Supabase and the web and Android clients.

## Language

### Platform & Consent

**BioMap Leyte**:
The public-facing wildlife observation platform operated by Makersphere for Leyte.
_Avoid_: Sentinel (internal project code name only)

**Contributor Consent**:
A signed-in user's explicit acceptance of the current Privacy Notice (RA 10173) and the CC BY-NC 4.0 license, required before submitting wildlife records.
_Avoid_: Consent (unqualified), cookie consent

**Privacy Notice**:
The versioned RA 10173 disclosure describing how BioMap Leyte collects, retains, and protects personal data.
_Avoid_: Terms, policy (unqualified)

**Attribution Preference**:
How a Contributor's approved observations are credited publicly: `display_name` (their display name) or `anonymous` ("Anonymous Contributor"). Stored as `profile.public_attribution_enabled`.
_Avoid_: Privacy setting, visibility

### People & Roles

**Public Visitor**:
An unauthenticated person who explores approved wildlife observations and reads public compliance notices.
_Avoid_: Guest, anonymous user

**Contributor**:
A signed-in person who has given Contributor Consent and submits, tracks, edits, or withdraws their own wildlife observations.
_Avoid_: Reporter, uploader, user

**Reviewer**:
A vetted researcher or faculty member who claims other Contributors' observations, verifies taxonomy and location sensitivity, and approves, rejects, or requests changes.
_Avoid_: Moderator, validator

**Administrator**:
A designated operator who holds Reviewer capabilities, can unclaim any claimed observation, and views or exports privacy-thresholded aggregate reports.
_Avoid_: Superuser, sysadmin (use System Administrator for console-level infrastructure operators)

**System Administrator**:
A Makersphere team member with infrastructure console access who manages backups, seeds Taxa, changes roles, reads the Audit Log, and fulfils data-subject requests.
_Avoid_: Admin (unqualified)

### Records & Privacy

**Observation**:
A single wildlife sighting submitted with photos, field notes, date, and location, progressing from submission through review to public approval or removal.
_Avoid_: Sighting, post, entry

**Draft**:
An Observation captured offline on Android before it has been synced to the backend.
_Avoid_: Pending observation, local post

**Sensitive Record**:
An observation flagged as location-sensitive by a Contributor, Reviewer, or taxon default so its exact coordinates are never disclosed publicly.
_Avoid_: Private post, hidden sighting

**Exact Location**:
The true GPS or map coordinates recorded for an observation, visible only to the submitting Contributor, Reviewers, and Administrators.
_Avoid_: Raw coordinates, GPS pin

**Public Location**:
The location published for an approved observation: either the Exact Location for non-sensitive records or a deterministic ~5 km grid centroid for Sensitive Records.
_Avoid_: Blurred location, map point

**Erasure**:
Fulfilling a person's data-deletion request by permanently removing their account, profile, and unapproved records while retaining already-approved observations anonymously as "Anonymous Contributor".
_Avoid_: Full wipe, account deactivation

**Retention Purge**:
The automated daily removal of expired rejected or withdrawn Observations (after 90 days), unattached photo uploads (after 24 hours), and Audit Logs (after 1 year).
_Avoid_: Cleanup job, garbage collection

### Review, Classification & Oversight

**Taxon**:
A curated organism classification in BioMap Leyte's reference list that a Contributor may suggest on submission and a Reviewer confirms on an Observation.
_Avoid_: Species tag, category label

**Claimed Name**:
A Contributor's optional free-text species guess submitted with an Observation when no curated Taxon is selected.
_Avoid_: Common name, user species

**AI Analysis**:
An unverified species suggestion produced for a single Observation and visible only to the submitting Contributor, Reviewers, and Administrators — never to Public Visitors and never authoritative.
_Avoid_: AI verdict, auto-identification

**Review Queue**:
The set of submitted Observations awaiting Reviewer triage and decision.
_Avoid_: Moderation queue, pending inbox

**Claim**:
A Reviewer's exclusive lock on another Contributor's Observation during review so no two Reviewers decide on the same record at once; an Administrator may unclaim any locked record.
_Avoid_: Assignment, checkout

**Needs Changes**:
An Observation status set by a Reviewer with a required reason indicating the submitting Contributor must revise and resubmit before approval.
_Avoid_: Draft, revision requested

**Review Event**:
An immutable record of a Reviewer or Administrator action on an Observation (claim, unclaim, decision, or sensitivity change).
_Avoid_: Review log, moderation note

**Audit Log**:
An immutable record of security-relevant actions storing only actor, action, and entity identifiers — never Observation content.
_Avoid_: Activity log, application log
