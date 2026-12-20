# ADDITIONAL MASTER PROMPT MODULE
# HERBY ADVANCED GROUP MANAGEMENT SYSTEM
## DIGI ANTI-INSPIRED FEATURE PARITY + AI GROUP ASSISTANT

**IMPORTANT INTEGRATION INSTRUCTION**

This is an ADDITIONAL MODULE to the existing HERBY MASTER DEVELOPMENT PROMPT.

Do not delete, rewrite, rename, reorder, or replace any existing section of the original master prompt.

Preserve the original architecture, project identity, technology stack, GitHub workflow, Runflare deployment requirements, and development roadmap.

Integrate this module into the existing Herby architecture as an additional advanced group-management capability.

The goal is to make Herby a comprehensive Telegram group-management system with functionality comparable to the publicly documented features of the popular Telegram group-management bot DIGI ANTI, while adding a much more advanced AI-powered conversation and automation layer.

Do not copy proprietary source code, private implementations, branding, or undocumented internal behavior from DIGI ANTI.

Build an original implementation using official Telegram APIs and maintainable software architecture.

---

# 1. PRIMARY OBJECTIVE

Herby must become a powerful, all-in-one Telegram group administrator.

It must be capable of handling the ordinary administrative tasks that a professional Telegram group-management bot is expected to perform.

The system must combine:

1. Traditional group administration.
2. Anti-spam protection.
3. Anti-link protection.
4. Automatic moderation.
5. Message cleanup.
6. Member management.
7. Administrator management.
8. Group permissions and locks.
9. Welcome and goodbye messages.
10. Automatic replies.
11. Custom commands.
12. Group statistics.
13. Group utilities.
14. AI-powered group conversations.
15. Natural-language administrative commands.
16. Automated moderation recommendations.
17. Configurable group rules.
18. Detailed administrative logs.

Herby must not be limited to a few predefined commands.

It must have a modular architecture that allows new group-management capabilities to be added without rewriting the core application.

---

# 2. ADVANCED GROUP MANAGEMENT DASHBOARD

Create a dedicated Group Management section inside the Herby web dashboard.

Each connected Telegram group must have its own management page.

Display:

- Group name.
- Group ID.
- Group username, if available.
- Group type.
- Member count, when available.
- Number of administrators, when available.
- Bot permission status.
- Group protection status.
- Active locks.
- Active filters.
- Anti-spam configuration.
- Welcome-message configuration.
- Automatic-reply configuration.
- Current restrictions.
- Recent moderation activity.
- Recent member activity.
- Scheduled group operations.

The administrator must be able to manage multiple groups independently.

Each group must have separate settings.

Never apply a configuration change to every group unless the administrator explicitly selects that behavior.

---

# 3. MESSAGE MANAGEMENT

Implement a comprehensive Message Management module.

## 3.1 Send Messages

Herby must be able to:

- Send text messages.
- Send formatted messages.
- Send announcements.
- Send images.
- Send videos.
- Send documents.
- Send audio.
- Send supported media groups.
- Send messages with inline keyboards.
- Send messages with buttons.
- Send polls where supported.
- Send scheduled announcements.
- Send administrative notices.
- Send welcome messages.
- Send rule reminders.
- Send moderation notifications.

Support Markdown or HTML formatting according to Telegram API requirements.

## 3.2 Edit Messages

Implement editing of messages where the API and message ownership permit it.

Features:

- Edit Herby's own messages.
- Update announcements.
- Correct automated replies.
- Update previously sent administrative notices.
- Edit supported media captions.
- Update inline keyboard markup.

Do not claim that Herby can edit every message sent by another user.

## 3.3 Delete Messages

Implement message deletion with the following options:

- Delete one selected message.
- Delete a message by replying to it.
- Delete messages from a selected user where supported.
- Delete recent messages in a defined range.
- Delete messages containing specified words.
- Delete messages containing links.
- Delete messages containing prohibited content.
- Delete repeated spam messages.
- Delete messages matching moderation filters.
- Delete selected service messages where supported.
- Delete multiple selected messages.
- Delete messages after a moderation decision.

Provide a bulk-cleanup interface.

Before large deletion operations, show a preview and require confirmation.

IMPORTANT:

Respect Telegram API deletion restrictions, including message-age limitations and administrator permissions.

When a requested deletion cannot be performed, report the exact reason.

Do not pretend that old messages can always be deleted.

## 3.4 Pin and Unpin Messages

Implement:

- Pin a message.
- Unpin a message.
- Pin an announcement.
- Replace an existing pinned message.
- View available pinned-message information.
- Unpin the latest pinned message.
- Unpin all pinned messages when explicitly authorized.
- Send pinned-message notifications according to group settings.

Support natural-language commands:

"Herby, pin this message."

"Herby, unpin the previous announcement."

"Herby, pin the group rules."

## 3.5 Message Forwarding

Where supported and authorized:

- Forward messages.
- Copy messages.
- Reformat copied content.
- Add an administrative caption.
- Prepare content for another connected platform.

Respect privacy, copyright, and source permissions.

---

# 4. MESSAGE CLEANUP AND PURGE SYSTEM

Build a powerful Purge Manager.

The administrator must be able to clean groups using commands or the dashboard.

Supported operations:

- Purge a selected number of recent messages.
- Purge a selected message range.
- Purge messages from a selected user where the API allows.
- Purge messages containing links.
- Purge messages containing prohibited words.
- Purge repeated spam.
- Purge selected media categories.
- Purge bot-generated messages where appropriate.
- Purge selected service messages where supported.
- Purge a selected moderation category.
- Purge messages before or after a selected reference message, within API limitations.

Provide:

- Purge preview.
- Estimated message count where available.
- Confirmation.
- Progress tracking.
- Success count.
- Failure count.
- Skipped-message count.
- Cleanup report.

Example natural-language commands:

"Herby, delete the last 100 messages."

"Herby, clean recent spam."

"Herby, remove messages containing advertising links."

"Herby, clean messages from this user."

"Herby, remove the selected messages."

Never repeatedly retry failed deletions without understanding the cause.

Use safe rate limits and Telegram API constraints.

---

# 5. MEMBER MANAGEMENT

Build a complete Member Manager.

## 5.1 Add and Invite Members

Implement supported member-invitation workflows:

- Generate group invite links.
- Generate temporary invite links.
- Generate links with expiration dates.
- Generate links with member limits.
- Generate invite links requiring administrator approval.
- Revoke invite links.
- Review join requests.
- Approve join requests.
- Decline join requests.
- Track available join information.

Where Telegram does not permit a bot to directly add an arbitrary user, use an official invite-link or join-request workflow.

Do not attempt to force-add users, bypass privacy restrictions, or message users who have not initiated contact.

## 5.2 Remove Members

Implement:

- Kick a member.
- Ban a member.
- Temporarily ban a member.
- Unban a member.
- Remove a member from the group where supported.
- Review banned users where available.
- Maintain a moderation history.

Require appropriate administrator permissions.

For sensitive member-removal actions, request administrator confirmation.

## 5.3 Mute and Restrict Members

Implement:

- Permanent mute where supported.
- Temporary mute.
- Timed restrictions.
- Unmute.
- Restrict text messages.
- Restrict media.
- Restrict links.
- Restrict stickers.
- Restrict polls.
- Restrict other supported message categories.
- Restore default permissions.

Support configurable restriction durations.

Examples:

- 5 minutes.
- 15 minutes.
- 1 hour.
- 12 hours.
- 24 hours.
- Custom duration.

Display the active restriction and expiration time.

## 5.4 Member Information

Display available information:

- User ID.
- Username.
- Display name.
- Current group status.
- Administrator status.
- Restriction status.
- Join information when available.
- Moderation history stored by Herby.
- Warning count.
- Points or reputation score.

Do not attempt to obtain private personal information that Telegram does not expose.

## 5.5 Member Lists

Provide supported lists:

- Administrators.
- Moderators.
- Special or trusted users.
- Restricted members.
- Banned members, where available.
- Pending join requests.
- Recent moderation cases.

---

# 6. ADMINISTRATOR MANAGEMENT

Build an Administrator Management module.

Features:

- Promote an eligible user.
- Demote an administrator where permitted.
- Display administrators.
- Display administrator permissions.
- Configure moderator roles inside Herby.
- Add a trusted moderator.
- Remove a trusted moderator.
- Configure moderator access.
- Protect the group owner.
- Protect designated administrators.
- Maintain administrator audit logs.

Herby must never grant permissions greater than those held by the acting administrator.

It must respect Telegram's administrator hierarchy.

It must not modify the owner's permissions without explicit authorization and supported platform permissions.

Support internal Herby roles:

- OWNER
- SUPER_ADMIN
- ADMIN
- MODERATOR
- TRUSTED_MEMBER
- REGULAR_MEMBER

Internal Herby roles must not be confused with actual Telegram administrator roles.

---

# 7. GROUP LOCKS AND PERMISSION CONTROL

Implement a comprehensive Group Lock Manager.

Administrators should be able to enable and disable restrictions independently.

Possible lock categories include:

## Text and Content Locks

- Text messages.
- Links.
- Hidden hyperlinks.
- Usernames.
- Hashtags.
- Mentions.
- Forwarded messages.
- External advertisements.

## Media Locks

- Photos.
- Videos.
- GIFs and animations.
- Stickers.
- Documents.
- Audio.
- Voice messages.
- Video notes.
- Contacts.
- Locations.
- Polls.
- Games and other supported message types.

## Group Feature Locks

- Member invitations.
- Pinning.
- Changing group information.
- Creating topics.
- Sending polls.
- Sending media.
- Other permissions exposed by Telegram.

Implement:

- Lock one category.
- Unlock one category.
- View current locks.
- Lock all supported member permissions.
- Restore the previous permission profile.
- Apply temporary restrictions.
- Schedule lock and unlock operations.

Never claim that a specific message type can be independently restricted unless the Telegram API supports that permission.

## Natural-language examples

"Herby, lock links."

"Herby, unlock photos."

"Herby, lock the group for one hour."

"Herby, allow text but block media."

"Herby, restore normal group permissions."

---

# 8. ANTI-SPAM AND ANTI-FLOOD PROTECTION

Build an advanced Anti-Spam Engine.

## 8.1 Flood Protection

Detect:

- Too many messages in a short period.
- Repeated identical messages.
- Excessive links.
- Excessive mentions.
- Repeated stickers.
- Repeated media.
- Very long repeated messages.
- Unusually rapid message bursts.

Allow administrators to configure:

- Maximum messages per interval.
- Maximum repeated messages.
- Maximum links per interval.
- Maximum mentions.
- Maximum characters per message.
- Maximum media submissions per interval.
- Cooldown duration.

Possible moderation actions:

- Warning.
- Delete offending messages.
- Temporary mute.
- Temporary restriction.
- Escalation to administrator review.

## 8.2 Anti-Link Protection

Detect:

- Standard URLs.
- Hidden hyperlinks.
- URL shorteners.
- Domain advertisements.
- Invite links.
- Suspicious external links.
- Repeated promotional links.

Provide:

- Link lock.
- Domain whitelist.
- Domain blacklist.
- Trusted-member exemptions.
- Administrator exemptions.
- Automatic moderation.

## 8.3 Anti-Phishing and Anti-Scam Protection

Identify suspicious messages using:

- Known malicious-domain lists.
- Repeated scam patterns.
- Suspicious promotional content.
- Impersonation indicators.
- AI-assisted content classification.

Do not automatically label a person as a criminal based only on an uncertain AI prediction.

Use confidence thresholds and administrator review for ambiguous cases.

## 8.4 Anti-Raid Protection

Detect sudden unusual joining activity.

Features:

- Join-rate monitoring.
- Temporary join-request approval mode where supported.
- Temporary restrictive mode.
- New-member verification.
- Administrator notifications.
- Raid incident logs.
- Safe recovery mode.

Do not use deceptive verification or collect unnecessary personal information.

---

# 9. WORD FILTER AND CONTENT FILTER SYSTEM

Implement a configurable word-filter system.

Features:

- Add prohibited words.
- Remove prohibited words.
- List filtered words.
- Add phrases.
- Add regular-expression patterns with safe validation.
- Case-insensitive matching.
- Persian and Arabic character normalization.
- Spacing normalization.
- Common character variation handling.
- Optional detection of obfuscated terms.
- Per-group filter configuration.
- Trusted-user exemptions.

When a filtered message is detected, apply the configured action:

- Warn.
- Delete.
- Temporarily mute.
- Escalate to an administrator.
- Record the incident.

Avoid overly aggressive filtering.

Provide a preview and testing interface so administrators can check filter behavior before enabling it.

---

# 10. WARNING AND PUNISHMENT SYSTEM

Build a configurable moderation and warning system.

Supported actions:

- Warn a member.
- Add a warning.
- Remove a warning.
- View warning history.
- Configure warning thresholds.
- Automatically apply a configured restriction after repeated violations.
- Temporarily mute.
- Temporarily ban.
- Permanently ban when authorized.
- Reset a member's warning count.

Example configurable policy:

- First violation: warning.
- Second violation: delete message and warning.
- Third violation: temporary mute.
- Further violations: administrator review.

All punishment rules must be configurable per group.

Never permanently punish a member based solely on uncertain AI classification.

---

# 11. WELCOME AND GOODBYE SYSTEM

Implement a customizable Welcome and Goodbye Manager.

Features:

- Welcome new members.
- Goodbye messages.
- Custom text.
- Media-based welcome messages.
- Inline buttons.
- Group rules.
- Member-specific placeholders.
- Enable or disable welcome messages.
- Enable or disable goodbye messages.
- Welcome templates.
- Language selection.

Support variables such as:

- USER_ID
- USERNAME
- FIRST_NAME
- LAST_NAME
- GROUP_NAME
- GROUP_ID
- DATE
- TIME
- MEMBER_COUNT, when available
- BOT_NAME

Allow administrators to preview messages.

---

# 12. CUSTOM COMMANDS AND AUTOMATIC RESPONSES

Build a Custom Command Manager.

Administrators should be able to create commands without modifying source code.

Examples:

/rules
/help
/social
/contact
/admins
/groupinfo
/report

Support Persian text commands as well.

Features:

- Add a custom command.
- Edit a custom command.
- Delete a custom command.
- Set command response.
- Attach buttons.
- Attach links.
- Attach supported media.
- Configure command permissions.
- Configure group-specific commands.
- Configure command aliases.

## Automatic Replies

Implement:

- Exact keyword matching.
- Phrase matching.
- Configurable aliases.
- Case-insensitive matching.
- Persian normalization.
- Context-aware responses.
- Optional AI-generated responses.
- Per-group automatic-reply configuration.

Avoid responding to every message indiscriminately.

Support configurable triggers:

- Direct mention of Herby.
- Reply to a Herby message.
- Specific keywords.
- Explicit commands.
- Questions addressed to the bot.

Include cooldowns to prevent excessive replies.

---

# 13. GROUP AI CHAT ASSISTANT

This is a major additional feature.

Herby must not only moderate groups.

It must also be able to participate as an intelligent assistant when appropriate.

Create a dedicated AI Group Conversation Engine.

## 13.1 Conversational Capabilities

Herby should be able to:

- Answer members' questions.
- Explain group rules.
- Explain how to use group features.
- Answer general knowledge questions.
- Summarize discussions.
- Explain technical topics.
- Translate messages.
- Rewrite text.
- Help members understand announcements.
- Provide useful suggestions.
- Answer questions about previously published information when available.
- Help administrators prepare announcements.
- Provide contextual responses.

## 13.2 Conversation Triggers

Support:

- Mentioning Herby.
- Replying to Herby.
- Explicitly calling Herby.
- Configured question keywords.
- Configured automatic-answer rules.
- Administrator commands.

Administrators must be able to configure whether Herby responds:

- Only when mentioned.
- Only when replied to.
- When selected keywords appear.
- When a member explicitly asks a question.
- Automatically within selected topics.

## 13.3 Conversation Context

Maintain limited and configurable group conversation context.

The system should be able to understand references such as:

"همون موضوع قبلی رو بیشتر توضیح بده."

"این رو خلاصه کن."

"جواب سؤال قبلی رو بده."

Use appropriate privacy controls.

Do not retain unnecessary private information.

Allow administrators to configure context duration and retention.

## 13.4 AI Moderation Assistant

Use AI to help detect:

- Repeated spam.
- Unanswered questions.
- Off-topic conversations.
- Potentially abusive messages.
- Repeated advertisements.
- Questions requiring administrator attention.

AI classification must be explainable.

Low-confidence moderation decisions should be sent to administrators rather than automatically punished.

## 13.5 Transparent Identity

Herby must clearly identify itself as an AI assistant.

It must never impersonate a real group member.

It must never generate fake human conversations.

It must not create deceptive engagement or artificial member activity.

Its purpose is to improve the usefulness and organization of the group.

---

# 14. GROUP STATISTICS AND REPORTS

Build a Group Analytics module.

Track available and authorized statistics:

- Message count.
- Messages per day.
- Messages per hour.
- Active participants.
- New members.
- Member departures.
- Moderation events.
- Deleted messages.
- Spam detections.
- Warnings.
- Mutes.
- Bans.
- Join requests.
- AI responses.
- Unanswered questions.

Provide:

- Daily reports.
- Weekly reports.
- Monthly reports.
- Moderation reports.
- Member activity reports.
- Spam reports.
- Group health summaries.

Do not claim to have historical information that was never collected or made available by Telegram.

Clearly distinguish actual API statistics from statistics collected by Herby after installation.

---

# 15. MEMBER REPUTATION AND INTERACTION TOOLS

Implement an optional, configurable member reputation system.

Features:

- Add points.
- Remove points.
- View points.
- Leaderboard.
- Member contribution summaries.
- Configurable reactions to useful participation.

All points must be based on transparent and configurable rules.

Do not encourage spam or meaningless message flooding to gain points.

Provide an administrator option to disable the system.

---

# 16. ENTERTAINMENT AND GROUP UTILITIES

Create a separate Group Utilities module.

Optional tools:

- Jokes.
- Riddles.
- Word games.
- Trivia questions.
- Educational quizzes.
- Translation.
- Text formatting.
- Weather information.
- Currency conversion.
- Time and date.
- Group rules.
- Group information.
- Help commands.

All tools must be optional and individually configurable.

Do not add gambling, betting, or financial speculation features.

Avoid excessive automated messages.

---

# 17. NATURAL-LANGUAGE ADMINISTRATION

All major group-management features must be accessible through natural-language commands.

Examples in Persian:

"هربی، لینک‌ها رو قفل کن."

"هربی، عکس فرستادن رو ممنوع کن."

"هربی، پیام‌های اسپم رو پاک کن."

"هربی، این پیام رو پین کن."

"هربی، این کاربر رو برای یک ساعت سکوت کن."

"هربی، این عضو رو از گروه حذف کن."

"هربی، لینک دعوت جدید بساز."

"هربی، پیام خوشامد رو تغییر بده."

"هربی، آمار امروز گروه رو بده."

"هربی، فهرست مدیران رو نمایش بده."

"هربی، قوانین گروه رو ارسال کن."

"هربی، به سؤال این عضو پاسخ بده."

"هربی، پیام‌های اخیر رو خلاصه کن."

"هربی، گروه رو برای ده دقیقه فقط خواندنی کن."

"هربی، تنظیمات گروه رو به حالت عادی برگردون."

The command engine must extract:

- Group.
- Target user.
- Target message.
- Requested action.
- Duration.
- Relevant content type.
- Permission requirements.

If the target is ambiguous, ask for clarification.

Do not execute a destructive action against an incorrectly identified user or message.

---

# 18. COMMAND SYSTEM AND PERSIAN ALIASES

Create a flexible command registry.

Every supported feature should be accessible through:

1. Dashboard controls.
2. Telegram slash commands where appropriate.
3. Persian natural-language commands.
4. English natural-language commands.

Examples of command aliases:

- قفل لینک
- بازکردن لینک
- قفل عکس
- بازکردن عکس
- قفل فیلم
- قفل رسانه
- قفل همگانی
- بازکردن همگانی
- حذف پیام
- پاکسازی
- پین
- لغو پین
- سکوت
- لغو سکوت
- بن
- رفع مسدودیت
- افزودن مدیر
- عزل مدیر
- افزودن ویژه
- عزل ویژه
- لیست مدیران
- لیست بن
- لیست سکوت
- خوشامد
- قوانین
- آمار
- گزارش
- راهنما

Aliases must be configurable.

Do not depend exclusively on exact string matching.

Use intent recognition for natural-language variations.

---

# 19. GROUP CONFIGURATION STORAGE

Create independent database settings for each group.

Store:

- Group identity.
- Group configuration.
- Lock configuration.
- Word filters.
- Anti-spam settings.
- Welcome settings.
- Goodbye settings.
- Custom commands.
- Auto-replies.
- Trusted users.
- Internal moderator roles.
- Warning rules.
- Active restrictions.
- Moderation history.
- Group AI configuration.
- Analytics preferences.

Changes in one group must not affect another group unintentionally.

Use database migrations.

Support backups and recovery.

---

# 20. PERMISSIONS AND SAFETY

All group-management operations must pass through Herby's permission system.

Before executing an operation:

1. Identify the requesting user.
2. Identify the target group.
3. Determine the user's actual Telegram role.
4. Check the user's Herby role.
5. Check the bot's Telegram permissions.
6. Validate the target.
7. Determine whether approval is necessary.
8. Execute the operation.
9. Record the result.

Protect the group owner and designated administrators.

Do not allow regular members to execute administrative commands.

Do not allow AI-generated instructions to bypass permissions.

For bulk deletion, member removal, bans, permission changes, and mass restrictions, require confirmation or a previously authorized explicit policy.

Prevent abuse of administrator privileges.

Keep an auditable history of administrative actions.

---

# 21. TELEGRAM API IMPLEMENTATION REQUIREMENTS

Use official Telegram Bot API functionality.

Use aiogram for the Telegram implementation.

Verify the latest official API capabilities before implementing each operation.

Important technical considerations:

- Bots may only receive certain messages depending on privacy settings and permissions.
- Group administration requires the appropriate administrator rights.
- Message deletion has platform restrictions.
- Member restrictions require appropriate permissions.
- Pinning requires the appropriate permissions.
- Invite-link management requires the appropriate permissions.
- Bots cannot arbitrarily add every user to every group.
- Bots cannot initiate a private conversation with a user who has not started the bot.
- Some member lists and historical information are not universally available.

Use webhook or long-polling architecture according to the deployment environment.

Avoid running multiple conflicting polling instances for the same bot token.

Handle Telegram API rate limits.

Handle network errors and temporary service failures.

---

# 22. TESTING REQUIREMENTS FOR GROUP MANAGEMENT

Create independent automated tests for:

- Message sending.
- Message editing.
- Message deletion.
- Message pinning.
- Message unpinning.
- Bulk cleanup.
- Member invitations.
- Join-request approval.
- Member removal.
- Member banning.
- Member unbanning.
- Temporary restrictions.
- Administrator promotion.
- Administrator demotion.
- Group locks.
- Group unlocks.
- Anti-link.
- Anti-spam.
- Flood detection.
- Word filtering.
- Welcome messages.
- Goodbye messages.
- Custom commands.
- Auto-replies.
- AI conversations.
- AI moderation.
- Group statistics.
- Permission enforcement.

Use mocked API calls for normal automated tests.

Use a dedicated test group for live integration testing.

Never perform destructive tests in a real production group.

---

# 23. GROUP MANAGEMENT ACCEPTANCE CRITERIA

The advanced Group Management module is complete only when:

- Herby can be added to an eligible Telegram group.
- Herby can verify its actual permissions.
- Herby can send group messages.
- Herby can pin and unpin supported messages.
- Herby can delete eligible messages.
- Herby can perform supported bulk cleanup.
- Herby can manage supported member restrictions.
- Herby can ban and unban members when authorized.
- Herby can generate invite links.
- Herby can process join requests where supported.
- Herby can configure group locks.
- Herby can detect configured spam patterns.
- Herby can apply word filters.
- Herby can send welcome messages.
- Herby can process custom commands.
- Herby can answer questions through AI.
- Herby can summarize group discussions using available context.
- Herby can generate group reports.
- Herby can record administrative actions.
- Herby respects platform restrictions.
- All sensitive operations are permission-checked.
- The dashboard displays real group settings.
- Automated tests pass.

A feature must not be marked complete until it has been tested.

---

# 24. DEVELOPMENT PRIORITY

Add this module to the existing Herby roadmap without removing or rewriting the original roadmap.

After the core AI and Telegram integration are stable, prioritize:

1. Telegram group connection.
2. Bot permission verification.
3. Message management.
4. Pin and unpin.
5. Member management.
6. Group locks.
7. Anti-link protection.
8. Anti-spam protection.
9. Word filters.
10. Warning and punishment system.
11. Message cleanup.
12. Welcome and goodbye messages.
13. Custom commands.
14. Automatic replies.
15. AI group assistant.
16. Group analytics.
17. Advanced moderation dashboard.

Build each feature as a reusable module.

---

# 25. FINAL INSTRUCTION

Herby must become a professional Telegram group-management platform with functionality comparable to the publicly documented DIGI ANTI feature set, combined with a much more advanced AI conversation engine.

The system must be capable of managing messages, members, permissions, group settings, spam protection, cleanup, announcements, moderation, and group conversations.

Do not build a superficial demonstration.

Build actual working functionality through official APIs.

Do not fake unavailable capabilities.

Do not violate platform restrictions.

Preserve the existing Herby architecture and integrate this module cleanly.

**Herby must be both an advanced group administrator and an intelligent AI assistant.**

END OF ADDITIONAL GROUP MANAGEMENT MODULE.