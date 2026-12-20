/**
 * Daily Polymath: daily email from your own Gmail account.
 *
 * Setup (once):
 *  1. Go to script.google.com, create a new project, and paste this file in.
 *  2. Project Settings (gear icon) > Script properties > add:
 *       SITE_URL    https://YOUR-USERNAME.github.io/YOUR-REPO/
 *       RECIPIENTS  friend1@example.com, friend2@example.com
 *  3. Run sendTestToMe once and approve the permissions. Check your inbox.
 *  4. Run installTrigger once. From then on the script checks every hour and
 *     emails each new packet exactly once, as soon as it appears on the site.
 *
 * Recipients are sent as BCC, so friends do not see each other's addresses.
 * Consumer Gmail scripts can email about 100 recipients a day.
 */

function installTrigger() {
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === 'checkAndSend') ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger('checkAndSend').timeBased().everyHours(1).create();
  Logger.log('Hourly trigger installed.');
}

function checkAndSend() {
  var props = PropertiesService.getScriptProperties();
  var latest = getLatestDay_();
  if (!latest) return;

  var lastSent = Number(props.getProperty('LAST_SENT_DAY') || 0);
  if (latest.day <= lastSent) return;

  // Do not send a packet that is more than two days old (for example after a long outage).
  var ageDays = (Date.now() - new Date(latest.date + 'T00:00:00Z').getTime()) / 86400000;
  if (ageDays > 2) {
    props.setProperty('LAST_SENT_DAY', String(latest.day));
    return;
  }

  var recipients = getRecipients_();
  if (!recipients.length) {
    Logger.log('No RECIPIENTS set; nothing sent.');
    return;
  }
  sendPacketEmail_(latest, recipients);
  props.setProperty('LAST_SENT_DAY', String(latest.day));
}

function sendTestToMe() {
  var latest = getLatestDay_();
  if (!latest) throw new Error('Could not read manifest.json from SITE_URL.');
  sendPacketEmail_(latest, []);
  Logger.log('Test email sent to ' + Session.getEffectiveUser().getEmail());
}

function getLatestDay_() {
  var site = getSiteUrl_();
  var res = UrlFetchApp.fetch(site + 'manifest.json?t=' + Date.now(), { muteHttpExceptions: true });
  if (res.getResponseCode() !== 200) {
    Logger.log('manifest.json returned HTTP ' + res.getResponseCode());
    return null;
  }
  var days = (JSON.parse(res.getContentText()).days || []);
  if (!days.length) return null;
  return days.reduce(function (a, b) { return b.day > a.day ? b : a; });
}

function sendPacketEmail_(d, bccList) {
  var site = getSiteUrl_();
  var link = site + d.file;
  var subject = 'Day ' + d.day + ': ' + d.topic;
  var html =
    '<div style="font-family:Georgia,serif;max-width:560px;line-height:1.6;color:#1a202c">' +
    '<p style="font:700 12px/1 Arial,sans-serif;letter-spacing:.08em;text-transform:uppercase;color:#1e4e79">' +
    'Day ' + d.day + ' &middot; ' + esc_(d.domain) + '</p>' +
    '<h2 style="margin:6px 0 10px">' + esc_(d.topic) + '</h2>' +
    (d.teaser ? '<p>' + esc_(d.teaser) + '</p>' : '') +
    '<p><a href="' + link + '" style="display:inline-block;background:#1e4e79;color:#fff;padding:12px 18px;' +
    'border-radius:8px;text-decoration:none;font-family:Arial,sans-serif;font-weight:bold">Open today\'s packet</a></p>' +
    '<p style="color:#5a6475;font-size:14px">About 40 minutes. Write your answers before you reveal anything. ' +
    'Earlier days: <a href="' + site + '">' + site + '</a></p>' +
    '<p style="color:#5a6475;font-size:12px">You are getting this because ' +
    esc_(Session.getEffectiveUser().getEmail()) + ' added you. Reply "stop" to be taken off the list.</p></div>';
  var options = {
    to: Session.getEffectiveUser().getEmail(),
    subject: subject,
    htmlBody: html,
    body: subject + '\n\n' + (d.teaser || '') + '\n\nOpen: ' + link,
    name: 'Daily Polymath'
  };
  if (bccList.length) options.bcc = bccList.join(',');
  MailApp.sendEmail(options);
}

function getSiteUrl_() {
  var site = PropertiesService.getScriptProperties().getProperty('SITE_URL');
  if (!site) throw new Error('Set the SITE_URL script property first.');
  return site.replace(/\/?$/, '/');
}

function getRecipients_() {
  var raw = PropertiesService.getScriptProperties().getProperty('RECIPIENTS') || '';
  return raw.split(/[,;\s]+/).filter(function (s) { return s.indexOf('@') > 0; });
}

function esc_(s) {
  return String(s || '').replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}
