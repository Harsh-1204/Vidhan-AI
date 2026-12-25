// n8n Code node: turn /api/check-new-bills alerts (instant & grouped daily/weekly digests) into email items.
const body = $json;
if (!body.success || !body.alerts_count) return [];

function esc(s) {
  return String(s || '').replace(/&/g, '&amp;').replace(/</g, '&lt;');
}

const items = [];
for (const a of (body.alerts || [])) {
  const notifIds = Array.isArray(a.notification_ids) && a.notification_ids.length
    ? a.notification_ids
    : (a.notification_id != null ? [a.notification_id] : []);
  const isDigest = a.alert_type === 'daily_digest' || a.alert_type === 'weekly_digest';

  if (isDigest && Array.isArray(a.bills) && a.bills.length > 0) {
    const freqLabel = a.alert_type === 'weekly_digest' ? 'Weekly Digest' : 'Daily Digest';
    let rowsHtml = '';
    for (const b of a.bills) {
      const linkHtml = b.bill_url
        ? '<a href="' + b.bill_url + '" style="color:#0f172a;font-weight:700;text-decoration:none;">' + esc(b.bill_title) + '</a>'
        : '<strong style="color:#0f172a;">' + esc(b.bill_title) + '</strong>';
      rowsHtml += '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-left:4px solid #7c3aed;border-radius:10px;padding:14px;margin-bottom:12px;">'
        + '<div style="font-size:15px;margin-bottom:4px;">' + linkHtml + '</div>'
        + '<div style="font-size:12px;color:#64748b;margin-bottom:8px;">' + esc(b.bill_ministry || 'Parliament') + ' &bull; ' + esc(b.bill_status || 'Updated') + ' &bull; ' + esc((b.notification_type || 'update').replace(/_/g, ' ')) + '</div>'
        + '<div style="font-size:13px;color:#334155;line-height:1.55;">' + esc(b.summary).replace(/\n/g, '<br>') + '</div>'
        + '</div>';
    }
    const html = '<div style="max-width:640px;margin:0 auto;font-family:Arial,sans-serif;">'
      + '<div style="text-align:center;margin-bottom:20px;"><span style="display:inline-block;background:#7c3aed;color:#fff;border-radius:12px;padding:10px 16px;font-size:18px;font-weight:700;">VidhanAI</span></div>'
      + '<div style="background:#ffffff;border-radius:16px;padding:28px;border:1px solid #e2e8f0;">'
      + '<p style="display:inline-block;background:#ede9fe;border:1px solid #8b5cf6;color:#5b21b6;font-size:13px;font-weight:700;padding:6px 12px;border-radius:999px;margin:0 0 14px;">' + freqLabel + ' &bull; ' + a.bills.length + ' Parliamentary Updates (' + esc(a.period_key || '') + ')</p>'
      + '<h1 style="margin:0 0 14px;color:#0f172a;font-size:20px;">Your ' + freqLabel + '</h1>'
      + rowsHtml
      + '<hr style="border:none;border-top:1px solid #e2e8f0;margin:22px 0;">'
      + '<p style="margin:0;color:#94a3b8;font-size:12px;">AI-generated summary - verify against official PRS/Sansad text. Manage alerts in VidhanAI.</p>'
      + '</div></div>';
    const subject = freqLabel + ': ' + a.bills.length + ' parliamentary update(s)';
    items.push({ json: { email: a.email, subject, html, notification_id: a.notification_id, notification_ids: notifIds } });
    continue;
  }

  const isStatus = a.alert_type === 'status_update';
  const isAmendment = a.alert_type === 'amendment_update';
  const banner = isStatus
    ? '<p style="display:inline-block;background:#fef3c7;border:1px solid #f59e0b;color:#92400e;font-size:13px;font-weight:700;padding:6px 12px;border-radius:999px;margin:0 0 14px;">Status updated: ' + esc(a.previous_status || 'Previous') + ' &rarr; ' + esc(a.bill_status) + '</p>'
    : isAmendment
      ? '<p style="display:inline-block;background:#e0e7ff;border:1px solid #6366f1;color:#3730a3;font-size:13px;font-weight:700;padding:6px 12px;border-radius:999px;margin:0 0 14px;">Bill amended / updated</p>'
      : '<p style="display:inline-block;background:#ecfdf5;border:1px solid #10b981;color:#065f46;font-size:13px;font-weight:700;padding:6px 12px;border-radius:999px;margin:0 0 14px;">New bill matching: ' + esc((a.matched_keywords || []).join(', ')) + '</p>';
  const summaryHtml = esc(a.summary).replace(/\n/g, '<br>');
  const html = '<div style="max-width:640px;margin:0 auto;font-family:Arial,sans-serif;">'
    + '<div style="text-align:center;margin-bottom:20px;"><span style="display:inline-block;background:#7c3aed;color:#fff;border-radius:12px;padding:10px 16px;font-size:18px;font-weight:700;">VidhanAI</span></div>'
    + '<div style="background:#ffffff;border-radius:16px;padding:28px;border:1px solid #e2e8f0;">'
    + banner
    + '<h1 style="margin:0 0 6px;color:#0f172a;font-size:20px;">' + esc(a.bill_title) + '</h1>'
    + '<p style="margin:0 0 14px;color:#64748b;font-size:13px;">Ministry of ' + esc(a.bill_ministry) + ' &bull; Status: ' + esc(a.bill_status) + '</p>'
    + '<div style="color:#334155;font-size:14px;line-height:1.65;">' + summaryHtml + '</div>'
    + (a.bill_url ? '<p style="margin:14px 0 0;"><a href="' + a.bill_url + '" style="color:#7c3aed;font-weight:600;">Read the full bill on PRS India</a></p>' : '')
    + '<hr style="border:none;border-top:1px solid #e2e8f0;margin:22px 0;">'
    + '<p style="margin:0;color:#94a3b8;font-size:12px;">AI-generated summary - may contain errors. Unsubscribe by signing in to VidhanAI Alerts.</p>'
    + '</div></div>';
  const subject = isAmendment
    ? 'Amendment update on a bill you track: ' + a.bill_title
    : isStatus
      ? 'Update on a bill you track: ' + a.bill_title
      : 'New bill for you: ' + a.bill_title;
  items.push({ json: { email: a.email, subject, html, notification_id: a.notification_id, notification_ids: notifIds } });
}
return items;
