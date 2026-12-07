import http from 'node:http';
import net from 'node:net';
import dns from 'node:dns/promises';
import fs from 'node:fs/promises';
import { appendFileSync } from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { chromium } from 'playwright';
import { paginationDecision, captureComplete, confirmedDescendingBoundary } from './coverage_policy.mjs';
import { parseDate, extractPublicationDates } from './date-policy.mjs';
import { inspectNoticeListStructure as inspectListStructure, extractNoticeListData,
  recognizedListShape, readableNoticeListShape, safeListDiagnostics, waitForNoticeListStructure }
  from './notice-list-shape.mjs';
import { PORTAL_HOST, isCampusHost, makeDestination, destinationApproved,
  readDestinationPolicy, evaluateCampusImageDestination } from './destination-policy.mjs';
import { parseConnectHead, proxyResponse } from './proxy-protocol.mjs';
import { classifyNavigationFailure } from './failure-policy.mjs';
import { browserNetworkArgs } from './host-resolver-policy.mjs';
import { inspectCategoryFrame, locateCategoryElement } from './category-adapter.mjs';
import { replayDemonstratedEntry } from './demonstrated-entry.mjs';
import { requestLimit } from './runtime-budget.mjs';
import { clickAndReadScriptNotice, noticeDetailSource } from './script-notice-entry.mjs';
import { homogeneousCategoryList, rowsMatchBoundMoreTransition, readNoticeBatch,
  locateCategoryMoreDom, resumeCursorForUnreadItem } from './notice-batch.mjs';
import { PORTAL_CATEGORIES, canonicalPortalCategory,
  portalCategoryAliasMap } from './portal-categories.mjs';
import { selectUniqueBoundPage } from './page-binding.mjs';
import { clickElementNext, canReuseBoundList } from './element-pagination.mjs';
import { waitForUniqueCategorySource } from './category-source.mjs';
import { deferredEntryDecision } from './gap-policy.mjs';
import { scanContentAssets, boundedAssetDownload } from './content-assets.mjs';
import { locateMovedNotice, matchRelocatedNotice } from './recovery-locator.mjs';

const PORTAL_URL = 'https://my.bjut.edu.cn/page/site/index';
const API_PORT = Number(process.env.P33_COLLECTOR_PORT || 18106);
const PROXY_PORT = Number(process.env.P33_PROXY_PORT || 18105);
function recordFatal(error, origin) {
  const frames = [...String(error?.stack || '').matchAll(/(?:collector|category-source|script-notice-entry|element-pagination)\.mjs:(\d+):(\d+)/g)]
    .slice(0, 6).map(match => ({line:Number(match[1]),column:Number(match[2])}));
  const code = ['ECONNRESET','EPIPE','ERR_HTTP_HEADERS_SENT','ERR_STREAM_WRITE_AFTER_END'].includes(error?.code)
    ? error.code : 'collector_fatal_unclassified';
  try { appendFileSync(path.join(PRIVATE_DIR,'collector-fatal-sanitized.jsonl'),
    JSON.stringify({at:new Date().toISOString(),origin,code,frames})+'\n',{encoding:'utf8',mode:0o600}); } catch {}
}
process.on('uncaughtExceptionMonitor',(error,origin)=>recordFatal(error,origin));
const TOKEN = process.env.P33_COLLECTOR_TOKEN || '';
if (!process.env.P33_PRIVATE_DIR || !path.isAbsolute(process.env.P33_PRIVATE_DIR)) throw new Error('Explicit absolute P33_PRIVATE_DIR required');
const PRIVATE_DIR = path.resolve(process.env.P33_PRIVATE_DIR);
const PROFILE_DIR = path.join(PRIVATE_DIR, 'edge-profile');
const ALLOW_FILE = path.join(PRIVATE_DIR, 'approved-origins.json');
const BODY_LIMIT = 2 * 1024 * 1024;
const NOTICE_LIMIT = 100_000;
const categories = [...PORTAL_CATEGORIES];
const categoryAliasMap = portalCategoryAliasMap();
const canonicalCategory = canonicalPortalCategory;

const approvedDestinations = new Map();
const legacyOrigins = new Set([PORTAL_HOST]);
const pendingDestinations = new Map();
const ephemeralImageDestinations = new Map();
const categoryActions = new Map();
const noticeLinks = new Map();
const noticeMetadata = new Map();
const noticeListCursors = new Map();
const scriptNoticeEntries = new Map();
const requestDecisions = new WeakMap();
let context = null;
let page = null;
let pageSelectionPending = true;
let browserStatus = 'disconnected';
let currentBudget = null;
let requestCounter = 0;
let blockedCount = 0;
let lastFailure = null;
let verifiedListBinding = null;
const proxyMetrics = { tcp_connections: 0, connect_requests: 0, auth_challenges: 0,
  auth_accepted: 0, approved_connects: 0, tunnels_established: 0, upstream_failures: 0 };

function proxyMetricsSnapshot() { return { ...proxyMetrics }; }

function inspectUrl(raw) {
  try {
    const u = new URL(raw);
    const host = u.hostname.toLowerCase().replace(/\.$/, '');
    const protocol = u.protocol.slice(0, -1).toLowerCase();
    const port = Number(u.port || (protocol === 'https' ? 443 : protocol === 'http' ? 80 : 0));
    if (!host || host === 'localhost' || host.endsWith('.localhost') || net.isIP(host)
        || u.username || u.password || /[\r\n\0]/.test(raw)) return null;
    return { u, host, protocol, port };
  } catch { return null; }
}

function safeUrl(raw) {
  const parsed = inspectUrl(raw);
  return parsed?.protocol === 'https' && parsed.port === 443 ? parsed : null;
}

function navigationFailure(error, requestedUrl) {
  if (typeof error?.code === 'string' && /^[a-z_]{3,80}$/.test(error.code)) return recordFailure(error.code, requestedUrl);
  const recent = lastFailure && Date.now() - lastFailure.at < 3000 ? lastFailure.code : null;
  const code = recent && ['destination_unverified', 'destination_dns_changed', 'destination_scope_denied',
    'destination_address_unsafe', 'dns_resolution_failed', 'proxy_authentication_failed',
    'proxy_connection_failed', 'proxy_tunnel_failed', 'tls_certificate_invalid', 'destination_connect_failed'].includes(recent)
    ? recent : classifyNavigationFailure(String(error?.message || ''));
  return recordFailure(code, requestedUrl);
}

function recordFailure(code, value = null) {
  const parsed = value ? inspectUrl(value) : null;
  lastFailure = { code, host: parsed?.host || null, protocol: parsed?.protocol || null,
    port: parsed?.port || null, at: Date.now() };
  if (code !== 'login_required' && code !== 'destination_unverified') browserStatus = code;
  return lastFailure;
}

function hasApprovedHost(host) {
  return [...approvedDestinations.values()].some(row => row.host === host);
}

function browserLaunchDiagnostic(error) {
  const message = String(error?.message || '').toLowerCase();
  if (error?.code === 'ENOENT' || message.includes('executable doesn\'t exist')) return 'browser_executable_missing';
  if (error?.code === 'EACCES' || error?.code === 'EPERM' || message.includes('access is denied')) return 'browser_permission_denied';
  if (/user data directory.*in use|profile.*already in use|singletonlock/.test(message)) return 'browser_profile_in_use';
  if (error?.name === 'TargetClosedError' || message.includes('target page, context or browser has been closed')) return 'browser_process_closed';
  if (/browsertype\.launchpersistentcontext|failed to launch|process exited/.test(message)) return 'browser_process_start_failed';
  return 'browser_launch_error_unclassified';
}

async function persistDestinations() {
  await fs.mkdir(PRIVATE_DIR, { recursive: true });
  const tmp = ALLOW_FILE + '.tmp';
  const value = { version: 2, legacy_origins: [...legacyOrigins].sort(),
    destinations: [...approvedDestinations.values()].sort((a, b) => a.destination_id.localeCompare(b.destination_id)) };
  await fs.writeFile(tmp, JSON.stringify(value), { mode: 0o600 });
  await fs.rename(tmp, ALLOW_FILE);
}

async function loadOrigins() {
  try {
    const policy = readDestinationPolicy(JSON.parse(await fs.readFile(ALLOW_FILE, 'utf8')));
    for (const host of policy.legacyHosts) legacyOrigins.add(host);
    for (const [id, destination] of policy.destinations) approvedDestinations.set(id, destination);
  } catch { /* no saved additional origins */ }
}

async function resolveDestination(host, protocol = 'https', port = 443, { allowUnapproved = false } = {}) {
  if (!isCampusHost(host) || protocol !== 'https' || Number(port) !== 443) return { candidate: null, approved: false, reason: 'destination_scope_denied' };
  // Do not resolve a new campus host merely because it appeared in page markup.
  // Only an explicit approval flow may inspect an unapproved candidate.
  if (!hasApprovedHost(host) && !allowUnapproved)
    return { candidate: null, approved: false, reason: 'destination_unverified' };
  let rows;
  try { rows = await dns.lookup(host, { all: true, verbatim: true }); }
  catch { return { candidate: null, approved: false, reason: 'dns_resolution_failed' }; }
  const candidate = makeDestination({ host, protocol, port, addresses: rows.map(row => row.address) });
  if (!candidate) return { candidate: null, approved: false, reason: 'destination_address_unsafe' };
  if (destinationApproved(candidate, approvedDestinations)) return { candidate, approved: true, reason: null };
  if (allowUnapproved) {
    for (const [id, previous] of pendingDestinations) {
      if (previous.host === candidate.host && id !== candidate.destination_id) pendingDestinations.delete(id);
    }
    pendingDestinations.set(candidate.destination_id, candidate);
  }
  return { candidate, approved: false, reason: hasApprovedHost(candidate.host) ? 'destination_dns_changed' : 'destination_unverified' };
}

async function approveDestination(id) {
  const pending = pendingDestinations.get(String(id || ''));
  if (!pending) return { approved: false, reason: 'destination_not_pending' };
  const current = await resolveDestination(pending.host, pending.protocol, pending.port, { allowUnapproved: true });
  if (!current.candidate || current.candidate.destination_id !== pending.destination_id) {
    pendingDestinations.delete(pending.destination_id);
    return { approved: false, reason: current.reason === 'destination_address_unsafe' ? current.reason : 'destination_dns_changed' };
  }
  approvedDestinations.set(pending.destination_id, pending);
  pendingDestinations.delete(pending.destination_id);
  await persistDestinations();
  return { approved: true, destination: pending };
}

async function destinationForUrl(parsed) {
  if (!parsed || parsed.protocol !== 'https' || parsed.port !== 443 || !isCampusHost(parsed.host))
    return { candidate: null, approved: false, reason: 'destination_scope_denied' };
  return resolveDestination(parsed.host, parsed.protocol, parsed.port);
}

async function resolveCampusImageDownload(parsed) {
  if (!parsed || parsed.protocol !== 'https' || parsed.port !== 443 || !isCampusHost(parsed.host)) {
    return { candidate: null, approved: false, reason: 'destination_scope_denied' };
  }
  let rows;
  try { rows = await dns.lookup(parsed.host, { all: true, verbatim: true }); }
  catch { return { candidate: null, approved: false, reason: 'dns_resolution_failed' }; }
  return evaluateCampusImageDestination({
    host: parsed.host,
    protocol: parsed.protocol,
    port: parsed.port,
    addresses: rows.map(row => row.address),
  });
}

function proxyServer() {
  return net.createServer(client => {
    proxyMetrics.tcp_connections++;
    client.setTimeout(15000);
    let buffered = Buffer.alloc(0);
    let upstream = null;
    let established = false;
    const fail = (status, phrase) => {
      if (!client.destroyed) client.end(proxyResponse(status, phrase));
    };
    const onData = async chunk => {
      buffered = Buffer.concat([buffered, chunk]);
      if (buffered.length > 8192) { client.off('data', onData); return fail(431, 'Request Header Fields Too Large'); }
      const end = buffered.indexOf('\r\n\r\n');
      if (end < 0) return;
      client.off('data', onData);
      proxyMetrics.connect_requests++;
      const head = buffered.subarray(0, end).toString('latin1');
      const parsed = parseConnectHead(head, TOKEN);
      if (!parsed.ok) {
        if (parsed.status === 407) proxyMetrics.auth_challenges++;
        if (parsed.reason === 'proxy_authentication_required') recordFailure('proxy_authentication_failed');
        return fail(parsed.status, parsed.phrase);
      }
      proxyMetrics.auth_accepted++;
      let destination = await resolveDestination(parsed.destination.host, parsed.destination.protocol, parsed.destination.port);
      if (!destination.approved && parsed.destination.protocol === 'https' && Number(parsed.destination.port) === 443) {
        const ephemeral = ephemeralImageDestinations.get(parsed.destination.host);
        if (ephemeral && ephemeral.refs > 0 && ephemeral.candidate) {
          destination = { candidate: ephemeral.candidate, approved: true, reason: null };
        }
      }
      if (!destination.approved) {
        blockedCount++;
        recordFailure(destination.reason, `https://${parsed.destination.host}/`);
        return fail(destination.reason === 'dns_resolution_failed' ? 502 : 403,
          destination.reason === 'dns_resolution_failed' ? 'Bad Gateway' : 'Forbidden');
      }
      proxyMetrics.approved_connects++;
      const addresses = destination.candidate.addresses;
      const rest = buffered.subarray(end + 4);
      const connectNext = index => {
        if (index >= addresses.length || client.destroyed) {
          recordFailure('destination_connect_failed', `https://${parsed.destination.host}/`);
          return fail(502, 'Bad Gateway');
        }
        const address = addresses[index];
        const socket = net.connect({ host: address, port: 443, family: net.isIP(address) });
        upstream = socket;
        socket.setTimeout(20000);
        socket.once('connect', () => {
          if (client.destroyed) return socket.destroy();
          established = true;
          proxyMetrics.tunnels_established++;
          lastFailure = null;
          browserStatus = 'connected';
          client.setTimeout(300000);
          socket.setTimeout(300000);
          client.write('HTTP/1.1 200 Connection Established\r\nProxy-Agent: P33-local\r\n\r\n');
          if (rest.length) socket.write(rest);
          client.pipe(socket); socket.pipe(client);
        });
        socket.once('timeout', () => socket.destroy(new Error('connect timeout')));
        socket.once('error', () => {
          if (established) {
            proxyMetrics.upstream_failures++;
            recordFailure('proxy_tunnel_failed', `https://${parsed.destination.host}/`);
            if (!client.destroyed) client.destroy();
          } else {
            proxyMetrics.upstream_failures++;
            connectNext(index + 1);
          }
        });
      };
      connectNext(0);
    };
    client.on('data', onData);
    client.on('timeout', () => {
      recordFailure('proxy_idle_timeout');
      if (upstream && !upstream.destroyed) upstream.destroy();
      client.destroy();
    });
    client.on('error', () => { if (upstream && !upstream.destroyed) upstream.destroy(); });
    client.on('close', () => { if (upstream && !upstream.destroyed) upstream.destroy(); });
  });
}

function campusInitiatedRequest(request) {
  const current = inspectUrl(request.url());
  if (!current || !isCampusHost(current.host)) return false;
  if (current.host === PORTAL_HOST) return true;
  try {
    const frameUrl = inspectUrl(request.frame().url());
    if (frameUrl && hasApprovedHost(frameUrl.host)) return true;
  } catch { /* frame may already be closed */ }
  let previous = request.redirectedFrom();
  let depth = 0;
  while (previous && depth++ < 8) {
    const prior = inspectUrl(previous.url());
    if (prior && (prior.host === PORTAL_HOST || hasApprovedHost(prior.host))) return true;
    previous = previous.redirectedFrom();
  }
  return false;
}

async function installRoutes(ctx) {
  const deny = async (route, reason) => {
    const request = route.request();
    let policySha = null;
    try { policySha = crypto.createHash('sha256').update(await fs.readFile(ALLOW_FILE)).digest('hex'); } catch {}
    const inspected = inspectUrl(request.url());
    requestDecisions.set(request, {decision:'deny',reason,policy_sha256:policySha,
      destination_sha256:crypto.createHash('sha256').update(request.url()).digest('hex'),
      destination_kind:inspected && !isCampusHost(inspected.host) ? 'external' : 'other',
      destination_label:inspected?.host==='mp.weixin.qq.com'?'微信公众号':null});
    return route.abort('blockedbyclient');
  };
  await ctx.route('**/*', async route => {
    const request = route.request();
    const inspected = inspectUrl(request.url());
    const parsed = safeUrl(request.url());
    if (!parsed) {
      blockedCount++;
      recordFailure(inspected?.protocol !== 'https' || inspected?.port !== 443
        ? 'destination_scope_denied' : 'external_destination_blocked', request.url());
      return deny(route, inspected?.protocol !== 'https' || inspected?.port !== 443
        ? 'destination_scope_denied' : 'external_destination_blocked');
    }
    const destination = await destinationForUrl(parsed);
    if (!destination.approved) {
      if (campusInitiatedRequest(request) && destination.reason !== 'destination_address_unsafe') {
        recordFailure(destination.reason, request.url());
      } else {
        recordFailure('external_destination_blocked', request.url());
      }
      blockedCount++;
      return deny(route, !isCampusHost(parsed.host) ? 'external_destination_blocked' : destination.reason);
    }
    if (currentBudget) {
      if (currentBudget.cancelled) return route.abort('blockedbyclient');
      const kind = request.resourceType();
      const metrics = currentBudget.metrics;
      metrics.observed_by_type[kind] = (metrics.observed_by_type[kind] || 0) + 1;
      if (request.isNavigationRequest()) metrics.navigation_requests++;
      if (Date.now() >= currentBudget.deadlineAt) {
        currentBudget.cancelled = true;
        return route.abort('blockedbyclient');
      }
      currentBudget.requests += 1;
      if (currentBudget.requests > currentBudget.limit) {
        currentBudget.exceeded = true;
        return route.abort('blockedbyclient');
      }
      // Permission checks above run even for unused presentation assets.
      if (currentBudget.trimAssets && ['image', 'font', 'media'].includes(kind)) {
        metrics.omitted_by_type[kind] = (metrics.omitted_by_type[kind] || 0) + 1;
        return route.abort('blockedbyclient');
      }
    }
    if (currentBudget) {
      const kind = request.resourceType();
      currentBudget.metrics.forwarded_by_type[kind] = (currentBudget.metrics.forwarded_by_type[kind] || 0) + 1;
    }
    return route.continue();
  });
}

async function ensurePage() {
  if (!context) throw Object.assign(new Error('unavailable'), { code: 'browser_disconnected' });
  const openPages = context.pages().filter(item => !item.isClosed());
  if (!openPages.length) throw Object.assign(new Error('unavailable'), { code: 'browser_closed', stage: 'page_binding' });
  // A persistent Edge profile can restore more than one tab. Re-resolve while
  // multiple tabs exist so a newly selected homepage is not shadowed by a
  // stale tab retained in the collector's `page` variable.
  if (pageSelectionPending || openPages.length > 1 || !openPages.includes(page)) {
    if (openPages.length === 1) page = openPages[0];
    else {
      const observations = [];
      for (const candidatePage of openPages) {
        const identity = await authenticatedPortalCheck(candidatePage, { requirePortalHost: true });
        if (!identity.connected) {
          observations.push({ identityConfirmed: false, pageBound: true, structureConfirmed: false });
          continue;
        }
        let resolved = { categories: [], frames: [] };
        try { resolved = await resolveCategoryActions(candidatePage); }
        catch { /* retain the candidate row with no confirmed structure */ }
        let listReady = false;
        for (const frameRow of resolved.frames) {
          try { if (await recognizedListCategory(frameRow)) { listReady = true; break; } }
          catch { /* an unavailable frame is not structural evidence */ }
        }
        observations.push({ identityConfirmed: true, pageBound: context.pages().includes(candidatePage),
          structureConfirmed: resolved.categories.some(row => row.status === 'available') || listReady });
      }
      const selected = selectUniqueBoundPage(observations);
      if (selected.index === null) throw Object.assign(new Error('binding'), {
        code: selected.reason, stage: 'page_binding' });
      page = openPages[selected.index];
    }
    pageSelectionPending = false;
  }
  page.setDefaultNavigationTimeout(25000);
  page.setDefaultTimeout(12000);
  return page;
}

function monitorPage(p) {
  p.on('requestfailed', request => {
    const code = classifyNavigationFailure(request.failure()?.errorText || '');
    const existing = lastFailure;
    if (code === 'unverified_destination_blocked' && existing
        && Date.now() - existing.at < 1500) return;
    recordFailure(code, request.url());
  });
  p.on('close', () => {
    if (page === p) {
      page = null;
      pageSelectionPending = true;
      recordFailure('browser_closed');
    }
  });
  p.on('crash', () => {
    if (page === p) { page = null; pageSelectionPending = true; }
    recordFailure('browser_process_closed');
  });
}

async function inspectApprovedCategoryFrames(p) {
  if (!p || p.isClosed() || !context?.pages().includes(p)) return [];
  const hosts = [...new Set([...legacyOrigins, ...[...approvedDestinations.values()].map(row => row.host)])];
  const rows = [];
  for (const frame of p.frames()) {
    const parsed = safeUrl(frame.url());
    if (!parsed || !isCampusHost(parsed.host) || !hasApprovedHost(parsed.host)) continue;
    try {
      const destination = await destinationForUrl(parsed);
      if (!destination.approved) continue;
      const summary = await inspectCategoryFrame(frame, categories, hosts,
        { moreNames: categories, aliasesByCategory: categoryAliasMap });
      rows.push({ page: p, frame, summary, bound: pageFrameBound({ page: p, frame }) });
    } catch { /* a permitted frame can still be unavailable while loading */ }
  }
  return rows;
}

async function resolveCategoryActions(p, frameRows = null) {
  const frames = frameRows || await inspectApprovedCategoryFrames(p);
  const hosts = [...new Set([...legacyOrigins, ...[...approvedDestinations.values()].map(row => row.host)])];
  const output = [];
  for (const name of categories) {
    const visibleFrames = frames.filter(row =>
      (row.summary.category_labels.find(label => label.name === name)?.visible_match_count || 0) > 0);
    const candidates = [];
    let moreCandidateCount = visibleFrames.reduce((sum, row) => sum +
      (row.summary.category_labels.find(label => label.name === name)?.locations || [])
        .filter(candidate => candidate.source_kind === 'more_control').length, 0);
    let denied = false;
    for (const row of visibleFrames) {
      const label = row.summary.category_labels.find(item => item.name === name);
      for (const candidate of label?.locations || []) {
        // Use the proven paired DOM locator for More controls; the generic
        // scanner remains the candidate source for ordinary category links.
        if (candidate.source_kind === 'more_control') continue;
        if (!candidate.actionable) {
          denied ||= candidate.href_present && !candidate.href_approved
            || candidate.target_hint_present && !candidate.target_hint_approved;
          continue;
        }
        const attrs = await readCategoryTarget(row.frame, name, hosts, candidate.candidate_index);
        if (!attrs || attrs.disabled || attrs.opens_new_page) continue;
        const rawTarget = attrs.href || attrs.target_hint;
        if (rawTarget) {
          const parsed = safeUrl(rawTarget);
          const destination = parsed ? await destinationForUrl(parsed)
            : { approved: false, reason: 'destination_scope_denied' };
          if (!parsed || !destination.approved) { denied = true; continue; }
        }
        candidates.push({ page: p, frame: row.frame, candidate, kind:
          candidate.source_kind === 'more_control' ? 'more_control'
            : candidate.action_kind === 'href' ? 'href' : 'control' });
      }
    }
    const domMoreFrames = [];
    for (const row of frames) {
      const binding = { page: row.page, frame: row.frame };
      if (!row.bound || !pageFrameBound(binding)) continue;
      let handle = null;
      try {
        handle = await row.frame.evaluateHandle(locateCategoryMoreDom, {
          category: name, categories, aliasesByCategory: categoryAliasMap, returnTarget: true
        });
        const target = handle.asElement();
        if (!target) continue;
        const attrs = await target.evaluate(element => ({
          href: element.hasAttribute('href') ? element.href : null,
          hint: element.getAttribute('formaction') || element.getAttribute('data-href') || element.getAttribute('data-url'),
          target: element.getAttribute('target') || '',
          disabled: Boolean(element.disabled) || element.getAttribute('aria-disabled') === 'true'
        }));
        if (attrs.disabled || (attrs.target && attrs.target.toLowerCase() !== '_self')) continue;
        const rawTarget = attrs.href || attrs.hint;
        if (rawTarget) {
          const parsed = safeUrl(new URL(rawTarget, row.frame.url()).href);
          const destination = parsed ? await destinationForUrl(parsed) : { approved: false };
          if (!parsed || !destination.approved) { denied = true; continue; }
        }
        domMoreFrames.push(row);
      } catch { /* a detached or inaccessible approved frame is not evidence */ }
      finally { if (handle) await handle.dispose().catch(() => {}); }
    }
    moreCandidateCount = Math.max(moreCandidateCount, domMoreFrames.length);
    for (const row of domMoreFrames) {
      candidates.push({ page: row.page, frame: row.frame,
        candidate: { source_kind: 'more_control', action_kind: 'control', actionable: true,
          candidate_index: -1, href_present: false, target_hint_present: false },
        kind: 'more_control' });
    }
    const priority = { more_control: 0, href: 1, control: 2 };
    candidates.sort((a, b) => priority[a.kind] - priority[b.kind]);
    const bestPriority = candidates.length ? priority[candidates[0].kind] : null;
    const best = candidates.filter(item => priority[item.kind] === bestPriority);
    const unique = best.length === 1 ? best[0] : null;
    const visibleCount = Math.max(domMoreFrames.length, visibleFrames.reduce((sum, row) => sum +
      (row.summary.category_labels.find(label => label.name === name)?.visible_match_count || 0), 0));
    output.push({ name, status: unique ? 'available'
      : best.length > 1 ? 'entry_locator_stale_or_ambiguous'
      : denied ? 'destination_unverified'
      : visibleCount ? 'not_actionable' : 'not_found',
      candidate_count: candidates.length, visible_match_count: visibleCount,
      frame_count: Math.max(visibleFrames.length, domMoreFrames.length),
      more_candidate_count: moreCandidateCount, action: unique });
  }
  return { frames, categories: output };
}

async function recognizedListCategory(frameRow, maxRows = 1000) {
  if (!frameRow?.bound || !pageFrameBound({ page: frameRow.page, frame: frameRow.frame })) return null;
  const data = await pageListData(frameRow.frame, { maxRows });
  if (data.looksLogin || data.structure.scan_limited || !readableNoticeListShape(data.structure)) return null;
  const visible = frameRow.summary.category_labels.filter(label => label.visible_match_count > 0);
  return categories.find(name => homogeneousCategoryList(data.rows, name,
    visible.length === 1 && visible[0].name === name)) || null;
}

async function readCategoryTarget(frame, name, hosts, candidateIndex) {
  const target = await locateCategoryElement(frame, name, hosts, candidateIndex,
    { names: categories, moreNames: categories, aliasesByCategory: categoryAliasMap });
  if (!target) return null;
  try {
    return await target.evaluate(element => ({
      tag: element.tagName.toLowerCase(), href: element.hasAttribute('href') ? element.href : null,
      target_hint: (() => {
        const raw = element.getAttribute('formaction') || element.getAttribute('data-href') || element.getAttribute('data-url');
        try { return raw ? new URL(raw, location.href).href : null; } catch { return raw; }
      })(),
      opens_new_page: Boolean(element.getAttribute('target') && element.getAttribute('target').toLowerCase() !== '_self'),
      disabled: Boolean(element.disabled) || element.getAttribute('aria-disabled') === 'true'
    }));
  } finally { await target.dispose(); }
}

async function inspectStructure() {
  if (!context) return { browser_open: false, page_count: 0, pages: [] };
  const allowedHosts = [...new Set([...legacyOrigins, ...[...approvedDestinations.values()].map(row => row.host)])];
  const openPages = context.pages().filter(item => !item.isClosed());
  const pages = [];
  for (let pageIndex = 0; pageIndex < openPages.length; pageIndex++) {
    const p = openPages[pageIndex];
    const pageUrl = inspectUrl(p.url());
    const frames = p.frames();
    const frameRows = [];
    for (let frameIndex = 0; frameIndex < frames.length; frameIndex++) {
      const frame = frames[frameIndex];
      const parsed = inspectUrl(frame.url());
      const approved = Boolean(parsed && parsed.protocol === 'https' && parsed.port === 443
        && hasApprovedHost(parsed.host));
      const row = { frame_index: frameIndex, main_frame: frame === p.mainFrame(), approved, inspected: false };
      if (approved) {
        try {
          const shape = await inspectCategoryFrame(frame, categories, allowedHosts,
            { moreNames: categories, aliasesByCategory: categoryAliasMap });
          shape.login_like = Boolean(await frame.locator('input[type="password"]').count())
            || /(?:login|auth|oauth|sso|cas)(?:\/|$)/i.test(parsed.u.pathname);
          frameRows.push({ ...row, inspected: true, ...shape });
        } catch {
          frameRows.push({ ...row, reason: 'frame_unavailable' });
        }
      } else {
        frameRows.push(row);
      }
    }
    pages.push({ page_index: pageIndex, portal_host_match: pageUrl?.host === PORTAL_HOST,
      frame_count: frames.length, frames: frameRows });
  }
  return { browser_open: true, page_count: openPages.length, pages };
}

async function launch() {
  if (context) return;
  if (!PRIVATE_DIR || !TOKEN) throw new Error('not_configured');
  await fs.mkdir(PRIVATE_DIR, { recursive: true });
  await loadOrigins();
  context = await chromium.launchPersistentContext(PROFILE_DIR, {
    channel: 'msedge', headless: false, serviceWorkers: 'block', acceptDownloads: false,
    ignoreHTTPSErrors: false,
    proxy: { server: `http://127.0.0.1:${PROXY_PORT}`, username: 'p33', password: TOKEN },
    args: [
      '--disable-background-networking', '--disable-component-update', '--disable-sync',
      '--disable-default-apps', '--no-first-run', '--disable-quic', '--disable-webrtc',
      ...browserNetworkArgs()
    ]
  });
  pageSelectionPending = true;
  context.on('page', p => { page = p; pageSelectionPending = true;
    p.setDefaultNavigationTimeout(25000); p.setDefaultTimeout(12000); monitorPage(p); });
  context.on('close', () => {
    context = null;
    page = null;
    pageSelectionPending = true;
    if (browserStatus !== 'disconnected') recordFailure('browser_closed');
  });
  await installRoutes(context);
}

async function authenticatedPortalCheck(p, { requirePortalHost = false } = {}) {
  if (!context) return { connected: false, login_required: false, reason: 'browser_disconnected' };
  if (!p || p.isClosed()) return { connected: false, login_required: false, reason: 'browser_closed' };
  try {
    const state = await p.evaluate(() => ({
      host: location.hostname.toLowerCase(),
      protocol: location.protocol.replace(/:$/, '').toLowerCase(),
      path: location.pathname.toLowerCase(),
      passwordFields: document.querySelectorAll('input[type="password"]').length
    }));
    const loginLike = state.passwordFields > 0 || /(?:login|auth|oauth|sso|cas)(?:\/|$)/i.test(state.path);
    if (loginLike) {
      browserStatus = 'login_required';
      return { connected: false, login_required: true, reason: 'login_required' };
    }
    const current = inspectUrl(p.url());
    if (!current || current.protocol !== 'https' || current.port !== 443) {
      const recent = lastFailure && Date.now() - lastFailure.at < 120000 ? lastFailure.code : 'portal_unavailable';
      browserStatus = recent;
      return { connected: false, login_required: false, reason: recent };
    }
    if (isCampusHost(state.host)) {
      const destination = await destinationForUrl(current);
      if (!destination.approved) {
        recordFailure(destination.reason, current.u.href);
        return { connected: false, login_required: false, reason: destination.reason };
      }
    }
    if (!isCampusHost(state.host)) {
      const recent = lastFailure && Date.now() - lastFailure.at < 120000 ? lastFailure.code : 'portal_unavailable';
      browserStatus = recent;
      return { connected: false, login_required: false, reason: recent };
    }
    if (requirePortalHost && state.host !== PORTAL_HOST) {
      browserStatus = 'portal_access_not_confirmed';
      return { connected: false, login_required: false, reason: 'portal_access_not_confirmed' };
    }
    return { connected: true, login_required: false, reason: null };
  } catch {
    const recent = lastFailure && Date.now() - lastFailure.at < 120000 ? lastFailure.code : 'navigation_failed';
    browserStatus = recent;
    return { connected: false, login_required: recent === 'login_required', reason: recent };
  }
}

async function safeLoginCheck(p) {
  const identity = await authenticatedPortalCheck(p, { requirePortalHost: true });
  if (!identity.connected) return { ...identity, stage: 'identity' };
  const verified = await readVerifiedListBinding(verifiedListBinding?.category);
  if (verified && verified.page === p) {
    browserStatus = 'connected'; lastFailure = null;
    return { connected: true, login_required: false, reason: null };
  }
  let resolved = { categories: [], frames: [] };
  try {
    // The portal hydrates some category controls after the document becomes
    // interactive. Give the shared parser a short, fixed readiness window.
    for (let attempt = 0; attempt < 20; attempt++) {
      if (p.isClosed() || !context?.pages().includes(p))
        return { connected: false, login_required: false, reason: 'page_frame_binding_lost', stage: 'page_binding' };
      resolved = await resolveCategoryActions(p);
      const actionable = resolved.categories.some(item => item.status === 'available' && item.action?.kind === 'more_control');
      let recognizedList = false;
      for (const row of resolved.frames) {
        try { recognizedList = Boolean(await recognizedListCategory(row)); }
        catch { recognizedList = false; }
        if (recognizedList) break;
      }
      if (actionable || recognizedList) {
        browserStatus = 'connected';
        lastFailure = null;
        return { connected: true, login_required: false, reason: null };
      }
      if (attempt < 19) await p.waitForTimeout(250);
    }
  } catch {
    const recent = lastFailure && Date.now() - lastFailure.at < 120000 ? lastFailure.code : 'navigation_failed';
    browserStatus = recent;
    return { connected: false, login_required: recent === 'login_required', reason: recent, stage: 'category_candidates' };
  }
  const reason = resolved.categories.some(item => item.status === 'entry_locator_stale_or_ambiguous')
    ? 'entry_locator_stale_or_ambiguous'
    : resolved.categories.some(item => item.status === 'destination_unverified')
      ? 'destination_unverified' : 'portal_structure_unrecognized';
  browserStatus = reason;
  return { connected: false, login_required: false, reason, stage: 'category_candidates' };
}

async function gotoPortal() {
  verifiedListBinding = null;
  if (currentBudget) currentBudget.metrics.homepage_navigations++;
  const p = await ensurePage();
  const initial = await destinationForUrl(inspectUrl(PORTAL_URL));
  if (!initial.approved) {
    recordFailure(initial.reason || 'destination_unverified', PORTAL_URL);
    throw Object.assign(new Error('portal'), { code: initial.reason || 'destination_unverified', stage: 'navigation_ready' });
  }
  try {
    const response = await p.goto(PORTAL_URL, { waitUntil: 'domcontentloaded', timeout: 25000 });
    if (response && [401, 403].includes(response.status())) {
      recordFailure('portal_http_rejected', PORTAL_URL);
      throw Object.assign(new Error('portal'), { code: 'portal_http_rejected', stage: 'navigation_ready' });
    }
    await p.waitForTimeout(500);
  } catch (error) {
    navigationFailure(error, PORTAL_URL);
    throw Object.assign(new Error('portal'), { code: lastFailure.code, stage: 'navigation_ready' });
  }
  const status = await safeLoginCheck(p);
  if (!status.connected) throw Object.assign(new Error('portal'), {
    code: status.reason || 'portal_unavailable', stage: status.stage || 'category_candidate' });
  return p;
}

async function categoryDiscovery() {
  const p = await gotoPortal();
  let resolved;
  for (let attempt = 0; attempt < 20; attempt++) {
    resolved = await resolveCategoryActions(p);
    if (categories.every(name => resolved.categories.some(item => item.name === name
        && item.status === 'available' && item.action?.kind === 'more_control'))) break;
    if (attempt < 19) await p.waitForTimeout(200);
  }
  if (!resolved.frames.length) throw Object.assign(new Error('portal'), {
    code: 'portal_structure_unrecognized', stage: 'category_candidates' });
  const hosts = [...new Set([...legacyOrigins, ...[...approvedDestinations.values()].map(row => row.host)])];
  categoryActions.clear();
  const output = [];
  for (const name of categories) {
    const row = resolved.categories.find(item => item.name === name);
    if (row?.status === 'available') categoryActions.set(name, {
      kind: row.action.kind, source_kind: row.action.candidate.source_kind,
      binding: { page: row.action.page, frame: row.action.frame },
      candidate_index: row.action.candidate.candidate_index
    });
    output.push({ name, status: row?.status || 'not_found', candidate_count: row?.candidate_count || 0,
      visible_match_count: row?.visible_match_count || 0, frame_count: row?.frame_count || 0 });
  }
  let searchFormAvailable = false;
  for (const frameRow of resolved.frames) {
    let actions = [];
    try { actions = await frameRow.frame.evaluate(() => [...document.forms]
      .filter(form => (form.method || 'get').toLowerCase() === 'get'
        && [...form.querySelectorAll('input')].some(input =>
          /search|query|keyword|关键字|关键词|检索|搜索/i.test(`${input.type} ${input.name} ${input.placeholder} ${input.getAttribute('aria-label') || ''}`)))
      .map(form => form.action)); } catch { continue; }
    for (const href of actions) {
      const parsed = safeUrl(href);
      if (!parsed) continue;
      const destination = await destinationForUrl(parsed);
      if (destination.approved) { searchFormAvailable = true; break; }
    }
    if (searchFormAvailable) break;
  }
  return { connected: categoryActions.size > 0, categories: output, search_form_available: searchFormAvailable,
    search_used: false, blocked_destinations: blockedCount > 0,
    pending_destinations: [...pendingDestinations.values()] };
}

async function pageListData(frame, { maxRows = 100000 } = {}) {
  const data = await extractNoticeListData(frame, { maxRows, allowScriptEntries: true });
  return {
    rows: data.rows || [],
    undatedCandidateCount: data.undated_candidate_count || 0,
    nextHref: data.next_href || null,
    nextDom: data.next_dom || null,
    nextDisabled: Boolean(data.next_disabled),
    hasPager: Boolean(data.has_pager),
    totalItems: Number.isInteger(data.total_item_count) ? data.total_item_count : null,
    totalPages: data.total_pages,
    currentPage: data.current_page,
    looksLogin: Boolean(data.login_like),
    structure: data
  };
}
function pageFrameBound(binding) {
  const page = binding?.page;
  const frame = binding?.frame;
  try {
    return Boolean(page && frame && !page.isClosed() && !frame.isDetached()
      && context?.pages().includes(page) && page.frames().includes(frame) && frame.page() === page);
  } catch { return false; }
}

const listSignature = data => crypto.createHash('sha256')
  .update(JSON.stringify(data.rows.map(row => [row.title, row.href || null,
    row.descriptor?.listPublishedAtRaw || row.descriptor?.dateText || null]))).digest('hex');

async function moveElementNext(binding, expectedPage) {
  const result = await clickElementNext({ frame: binding.frame, expectedPage,
    isBound: () => pageFrameBound(binding) && !currentBudget?.exceeded && !currentBudget?.cancelled,
    isAllowed: async () => {
      const parsed = safeUrl(binding.frame.url());
      return Boolean(parsed && (await destinationForUrl(parsed)).approved);
    }, readPage: () => pageListData(binding.frame), signature: listSignature });
  if (result.data && verifiedListBinding?.frame === binding.frame
      && verifiedListBinding.url === binding.frame.url()) {
    verifiedListBinding.currentPage = result.data.currentPage;
    verifiedListBinding.signature = listSignature(result.data);
  }
  return result;
}

async function restoreListPage(binding, listUrl, pageNumber) {
  if (!Number.isInteger(pageNumber) || pageNumber < 1 || pageNumber > 10000)
    return { error: 'resume_cursor_invalid' };
  const parsed = safeUrl(listUrl);
  if (!parsed || !(await destinationForUrl(parsed)).approved || !pageFrameBound(binding))
    return { error: 'resume_cursor_invalid' };
  let data = await pageListData(binding.frame);
  if (binding.frame.url() !== listUrl || data.currentPage > pageNumber || !data.rows.length) {
    if (currentBudget) currentBudget.metrics.list_restore_navigations++;
    await binding.frame.goto(listUrl, { waitUntil: 'domcontentloaded', timeout: 25000 });
    for (let attempt = 0; attempt < 40; attempt++) {
      if (!pageFrameBound(binding)) return { error: 'page_frame_binding_lost' };
      data = await pageListData(binding.frame);
      if (data.looksLogin) return { error: 'login_required' };
      if (data.rows.length && data.structure.element_pager?.recognized) break;
      await binding.page.waitForTimeout(250);
    }
  }
  const deadline = Date.now() + 90000;
  while (data.currentPage < pageNumber) {
    if (currentBudget?.exceeded || currentBudget?.cancelled || Date.now() > deadline)
      return { error: currentBudget?.cancelled ? 'cancelled' : 'request_limit' };
    const moved = await moveElementNext(binding, data.currentPage);
    if (moved.error) return moved;
    data = moved.data;
  }
  if (data.currentPage !== pageNumber || !data.rows.length) return { error: 'resume_cursor_invalid' };
  // A restore can go backwards via navigation as well as forwards via Next.
  // Keep the verified binding current in both cases; otherwise status falls
  // back to scanning a homepage that is no longer open and reports a timeout.
  if (verifiedListBinding?.frame === binding.frame && verifiedListBinding.url === binding.frame.url()) {
    verifiedListBinding.currentPage = data.currentPage;
    verifiedListBinding.signature = listSignature(data);
  }
  return { data };
}

async function inspectListScroll(binding, initialCount) {
  if (!pageFrameBound(binding)) return { code: 'page_frame_binding_lost' };
  const { page, frame } = binding;
  const initialUrl = frame.url();
  const handle = await frame.evaluateHandle(() => {
    const date = /20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}/;
    const nodes = [...new Set([document.scrollingElement, ...document.querySelectorAll('*')])].filter(Boolean);
    const matches = nodes.filter(element => {
      const style = getComputedStyle(element), box = element.getBoundingClientRect();
      if (box.width < 50 || box.height < 50 || element.scrollHeight <= element.clientHeight + 8) return false;
      if (element !== document.scrollingElement && !/auto|scroll/.test(style.overflowY)) return false;
      return [...element.querySelectorAll('li,tr,article,[role="listitem"]')]
        .filter(row => date.test(row.innerText || row.textContent || '')).length >= 2;
    });
    const leaves = matches.filter(element => !matches.some(other => other !== element && element.contains(other)));
    return leaves.length === 1 ? leaves[0] : null;
  });
  try {
    const target = handle.asElement();
    if (!target) return { code: 'scroll_container_not_unique', initial_count: initialCount };
    const state = async () => target.evaluate(element => ({ top: Math.round(element.scrollTop),
      height: element.scrollHeight, viewport: element.clientHeight,
      at_bottom: element.scrollTop + element.clientHeight >= element.scrollHeight - 2 }));
    const before = await state();
    let after = before, count = initialCount, steps = 0;
    for (; steps < 3 && !currentBudget?.exceeded; steps++) {
      if (!pageFrameBound(binding) || frame.url() !== initialUrl) return { code: 'page_frame_binding_lost' };
      await target.hover({ timeout: 3000 });
      await page.mouse.wheel(0, 3000);
      await page.waitForTimeout(700);
      after = await state();
      count = (await pageListData(frame, { maxRows: 5000 })).rows.length;
      if (count > initialCount || after.at_bottom) { steps++; break; }
    }
    return { code: 'observed', initial_count: initialCount, after_count: count, steps,
      before, after, appended: count > initialCount };
  } finally { await handle.dispose(); }
}

function entryEvidence(structure, data) {
  const first = data.rows?.[0] || null;
  const target = first ? safeUrl(first.href) : null;
  const firstTargetApproved = Boolean(target && hasApprovedHost(target.host));
  return {
    entry_target_count: Number.isInteger(structure.entry_target_count) ? structure.entry_target_count : 0,
    locatable_entry_count: data.rows?.length || 0,
    first_entry_locatable: Boolean(first),
    first_entry_target_approved: firstTargetApproved,
    ...(first?.entry_kind === 'script' ? { first_script_entry_locatable: first.descriptor?.version === 1 } : {})
  };
}

async function waitForDemonstratedList(binding, blockedBefore, initialFrameUrl, beforeShape, delayMs = 250) {
  const { page, frame } = binding || {};
  const result = await waitForNoticeListStructure(frame, beforeShape, {
    timeoutMs: 12000,
    intervalMs: delayMs,
    initialFrameUrl,
    allowScriptEntries: true,
    // Home widgets also hydrate after a click. The demonstrated eight-column
    // list is ready only when its observed pager (or explicit empty list) exists.
    acceptStructure: async structure => Boolean(structure.element_pager?.recognized
      || (structure.total_item_count_present && structure.total_item_count === 0)),
    isBound: () => pageFrameBound(binding),
    isAllowed: async () => {
      // Other blocked assets do not establish that this bound list destination
      // is forbidden. Routes/proxy still block them; validate the actual frame.
      if (!pageFrameBound(binding)) return { approved: false, reason: 'page_frame_binding_lost' };
      const parsed = inspectUrl(frame.url());
      if (!parsed || parsed.protocol !== 'https' || parsed.port !== 443
          || !isCampusHost(parsed.host) || !hasApprovedHost(parsed.host)) {
        return { approved: false, reason: 'destination_scope_denied' };
      }
      const destination = await destinationForUrl(parsed);
      return { approved: destination.approved === true, reason: destination.reason || 'destination_scope_denied' };
    }
  });
  if (result.error) return { error: result.error, stage: 'list_wait', diagnostics: result.diagnostics };
  return {
    page, frame, structure: result.structure, diagnostics: result.diagnostics,
    stage: 'list_parse', transition: result.diagnostics?.transition || null
  };
}

async function openDemonstratedMoreList(binding, options, { category = '校发通知', structureOnly = false } = {}) {
  const page = binding?.page;
  const frame = binding?.frame;
  if (!pageFrameBound(binding)) return { error: 'page_frame_binding_lost', stage: 'page_binding' };
  const sourceUrl = safeUrl(frame.url());
  if (!sourceUrl || !hasApprovedHost(sourceUrl.host)) {
    return { error: 'destination_scope_denied', stage: 'page_binding' };
  }
  const sourceDestination = await destinationForUrl(sourceUrl);
  if (!sourceDestination.approved) {
    return { error: sourceDestination.reason || 'destination_scope_denied', stage: 'page_binding' };
  }

  try { await page.bringToFront(); }
  catch { return { error: 'page_frame_binding_lost', stage: 'page_binding' }; }
  if (!pageFrameBound(binding)) return { error: 'page_frame_binding_lost', stage: 'page_binding' };

  let beforeShape, beforeData, beforeSummary;
  try {
    beforeShape = await inspectListStructure(frame);
    beforeData = await pageListData(frame, { maxRows: 5000 });
    beforeSummary = await inspectCategoryFrame(frame, categories, [...new Set([...legacyOrigins,
      ...[...approvedDestinations.values()].map(row => row.host)])],
    { moreNames: categories, aliasesByCategory: categoryAliasMap });
  } catch { return { error: 'page_frame_binding_lost', stage: 'list_parse' }; }
  const beforeDiagnostics = safeListDiagnostics(beforeShape,
    { same_page_bound: true, same_frame_bound: true });
  if (beforeShape.scan_limited || beforeData.structure.scan_limited)
    return { error: 'list_scan_limited', stage: 'list_parse', diagnostics: beforeDiagnostics };
  if (beforeData.looksLogin) return { error: 'login_required', stage: 'list_parse', diagnostics: beforeDiagnostics };

  const visibleCategories = beforeSummary.category_labels.filter(label => label.visible_match_count > 0);
  const soleCategory = visibleCategories.length === 1 && visibleCategories[0].name === category;
  const label = beforeSummary.category_labels.find(item => item.name === category);
  const pairedMore = (label?.locations || []).filter(candidate => candidate.source_kind === 'more_control'
    && candidate.actionable);
  let targetHandle = null;
  let target = null;
  try {
    targetHandle = await frame.evaluateHandle(locateCategoryMoreDom, {
      category, categories, aliasesByCategory: categoryAliasMap, returnTarget: true
    });
    target = targetHandle.asElement();
  } catch { if (targetHandle) await targetHandle.dispose().catch(() => {}); targetHandle = null; }
  const alreadyList = readableNoticeListShape(beforeShape)
    && !target
    && homogeneousCategoryList(beforeData.rows, category, soleCategory);
  if (alreadyList) {
    if (targetHandle) await targetHandle.dispose().catch(() => {});
    const entries = entryEvidence(beforeData.structure, beforeData);
    if (!entries.first_entry_locatable) return { error: 'entry_target_not_found', stage: 'list_parse',
      diagnostics: beforeDiagnostics, entry_evidence: entries };
    if (structureOnly) return { already_on_list: true, stage: 'list_parse',
      diagnostics: beforeDiagnostics, entry_evidence: entries };
    return { page, frame, structure: beforeData.structure, data: beforeData, already_on_list: true,
      entry_method: 'reuse_list', stage: 'list_parse', entry_evidence: entries };
  }

  if (!target) {
    if (targetHandle) await targetHandle.dispose().catch(() => {});
    return { error: pairedMore.length > 1 || label?.visible_match_count > 1
      ? 'entry_locator_stale_or_ambiguous' : 'portal_structure_unrecognized',
      stage: 'category_candidate', diagnostics: beforeDiagnostics,
      candidate_count: pairedMore.length, label_count: label?.visible_match_count || 0 };
  }

  if (!pageFrameBound(binding)) {
    await targetHandle.dispose().catch(() => {});
    return { error: 'page_frame_binding_lost', stage: 'page_binding' };
  }
  if (!targetHandle) return { error: 'portal_structure_unrecognized', stage: 'more_candidate' };
  const attrs = await target.evaluate(element => ({
    href: element.hasAttribute('href') ? element.href : null,
    hint: element.getAttribute('formaction') || element.getAttribute('data-href') || element.getAttribute('data-url'),
    target: element.getAttribute('target') || '', disabled: Boolean(element.disabled)
      || element.getAttribute('aria-disabled') === 'true'
  }));
  if (attrs.disabled || (attrs.target && attrs.target.toLowerCase() !== '_self')) {
    await targetHandle.dispose();
    return { error: 'entry_locator_stale_or_ambiguous', stage: 'more_candidate' };
  }
  const rawTarget = attrs.href || attrs.hint;
  if (rawTarget) {
    const parsed = safeUrl(new URL(rawTarget, frame.url()).href);
    if (!parsed || !(await destinationForUrl(parsed)).approved) {
      await targetHandle.dispose();
      return { error: 'destination_scope_denied', stage: 'more_candidate' };
    }
  }
  const blockedBefore = blockedCount;
  try { await target.click({ timeout: 8000 }); }
  catch { await targetHandle.dispose(); return { error: 'normal_click_failed', stage: 'more_click' }; }
  await targetHandle.dispose();
  if (!pageFrameBound(binding)) return { error: 'page_frame_binding_lost', stage: 'more_click' };
  if (options.delayMs) await page.waitForTimeout(Math.min(options.delayMs, 2000));
  const opened = await waitForDemonstratedList(binding, blockedBefore, sourceUrl.u.href,
    beforeShape, options.delayMs || 250);
  if (opened.error) return { ...opened, entry_method: 'dom_normal_click',
    evidence: { normal_click_performed: true, same_page_bound: pageFrameBound(binding) } };

  const clickEvidence = { normal_click_performed: true,
    same_page_bound: pageFrameBound(binding), same_frame_bound: pageFrameBound(binding) };
  const data = await pageListData(frame, { maxRows: structureOnly ? 5000 : 100000 });
  if (data.looksLogin) return { error: 'login_required', stage: 'list_parse', evidence: clickEvidence,
    diagnostics: safeListDiagnostics(data.structure, opened.diagnostics?.transition) };
  if (data.structure.scan_limited) return { error: 'list_scan_limited', stage: 'list_parse', evidence: clickEvidence,
    diagnostics: safeListDiagnostics(data.structure, opened.diagnostics?.transition) };
  const afterSummary = await inspectCategoryFrame(frame, categories, [...new Set([...legacyOrigins,
    ...[...approvedDestinations.values()].map(row => row.host)])],
  { moreNames: categories, aliasesByCategory: categoryAliasMap });
  const afterVisible = afterSummary.category_labels.filter(item => item.visible_match_count > 0);
  const soleAfterCategory = afterVisible.length === 1 && afterVisible[0].name === category;
  const transition = opened.diagnostics?.transition;
  const boundMoreTransition = clickEvidence.normal_click_performed
    && clickEvidence.same_page_bound && clickEvidence.same_frame_bound
    && transition?.semantic_list_shape_changed === true
    && transition?.same_page_bound === true && transition?.same_frame_bound === true
    && pageFrameBound(binding);
  const explicitEmptyList = data.rows.length === 0 && data.structure.total_item_count_present === true
    && data.totalItems === 0 && data.hasPager;
  const categoryRowsMatch = homogeneousCategoryList(data.rows, category, soleAfterCategory)
    || rowsMatchBoundMoreTransition(data.rows, category, boundMoreTransition);
  if ((!readableNoticeListShape(data.structure) && !explicitEmptyList)
      || (!categoryRowsMatch && !explicitEmptyList))
    return { error: 'list_structure_unrecognized', stage: 'list_parse', evidence: clickEvidence,
      diagnostics: safeListDiagnostics(data.structure, opened.diagnostics?.transition) };
  const entries = entryEvidence(data.structure, data);
  if (!entries.first_entry_locatable && !explicitEmptyList) return { error: 'entry_target_not_found', stage: 'list_parse', evidence: clickEvidence,
    diagnostics: safeListDiagnostics(data.structure, opened.diagnostics?.transition), entry_evidence: entries };
  if (!entries.first_entry_target_approved && data.rows[0]?.entry_kind !== 'script')
    return { error: 'destination_scope_denied', stage: 'list_parse', evidence: clickEvidence,
      diagnostics: safeListDiagnostics(data.structure, opened.diagnostics?.transition), entry_evidence: entries };
  const result = { ...opened, stage: 'complete', structure: data.structure, data, entry_evidence: entries,
    entry_method: 'dom_normal_click', evidence: clickEvidence };
  return structureOnly ? { stage: result.stage, diagnostics: result.diagnostics,
    entry_evidence: result.entry_evidence, entry_method: result.entry_method, evidence: result.evidence } : result;
}
async function readVerifiedListBinding(name) {
  const cached = verifiedListBinding;
  if (cached?.category === name && pageFrameBound(cached)) {
    const current = safeUrl(cached.frame.url());
    const allowed = current && (await destinationForUrl(current)).approved;
    const identity = allowed && await authenticatedPortalCheck(cached.page);
    const data = await pageListData(cached.frame);
    const checked = { category: name, cachedCategory: cached.category,
      bindingValid: pageFrameBound(cached), destinationAllowed: Boolean(allowed), identityReady: Boolean(identity?.connected),
      sameUrl: cached.frame.url() === cached.url, currentPage: data.currentPage, cachedPage: cached.currentPage,
      signature: listSignature(data), cachedSignature: cached.signature,
      recognized: Boolean(data.structure.element_pager?.recognized) && readableNoticeListShape(data.structure),
      scanLimited: data.structure.scan_limited, looksLogin: data.looksLogin };
    const reusable = canReuseBoundList(checked);
    try { appendFileSync(path.join(PRIVATE_DIR,'list-binding-sanitized.jsonl'),JSON.stringify({
      at:new Date().toISOString(),category:name,current_page:data.currentPage,cached_page:cached.currentPage,
      same_url:checked.sameUrl,signature_matches:checked.signature===checked.cachedSignature,
      recognized:checked.recognized,reused:reusable })+'\n',{encoding:'utf8',mode:0o600}); } catch {}
    if (reusable)
      return { page: cached.page, frame: cached.frame, data, structure: data.structure,
        already_on_list: true, entry_method: 'reuse_verified_list' };
  }
  return null;
}

async function openCategoryAction(name, options, { structureOnly = false } = {}) {
  const verified = !structureOnly && await readVerifiedListBinding(name);
  if (verified) {
    if (currentBudget) currentBudget.metrics.verified_list_reuses++;
    return verified;
  }
  const p = await gotoPortal();
  const found = await waitForUniqueCategorySource({ page: p, category: name,
    resolve: resolveCategoryActions, isBound: pageFrameBound, recognizedList: recognizedListCategory });
  if (found.error) return found;
  return openDemonstratedMoreList(found.source, options, { category: name, structureOnly });
}

async function listCategory(name, options) {
  let opened;
  try { opened = await openCategoryAction(name, options); }
  catch (error) {
    return { category: name, pages: 0, items: [], complete: false,
      reason: safeDiagnosticCode(error?.code),
      stage: diagnosticStages.has(error?.stage) ? error.stage : 'category_candidate' };
  }
  if (opened.error) return { category: name, pages: 0, items: [], complete: false,
    reason: opened.error, stage: opened.stage || 'category_candidate',diagnostics:opened.diagnostics || null };
  const p = opened.page;
  const listFrame = opened.frame;
  if (opened.data.structure.element_pager?.recognized) verifiedListBinding = {
    page: p, frame: listFrame, category: name, url: listFrame.url(),
    currentPage: opened.data.currentPage, signature: listSignature(opened.data) };
  let next = null;
  let nextDom = null;
  let currentData = opened.data;
  let rowOffset = 0;
  let continuation = null;
  if (options.resumeCursor) {
    const resume = safeUrl(options.resumeCursor.url);
    const destination = resume ? await destinationForUrl(resume) : { approved: false };
    if (!resume || !destination.approved || !Number.isInteger(options.resumeCursor.offset || 0)
        || (options.resumeCursor.offset || 0) < 0) {
      return { category: name, pages: 0, items: [], complete: false, reason: 'resume_cursor_invalid' };
    }
    try {
      if (options.resumeCursor.page_number !== undefined || opened.data.structure.element_pager?.recognized) {
        const restored = await restoreListPage({ page: p, frame: listFrame }, resume.u.href,
          options.resumeCursor.page_number ?? 1);
        if (restored.error) return { category: name, pages: 0, items: [], complete: false,
          reason: restored.error, stage: 'list_parse', next_cursor: options.resumeCursor };
        currentData = restored.data;
        rowOffset = options.resumeCursor.offset || 0;
      } else {
      const response = await listFrame.goto(resume.u.href, { waitUntil: 'domcontentloaded', timeout: 25000 });
      if (response && [401, 403].includes(response.status())) {
        return { category: name, pages: 0, items: [], complete: false, reason: 'portal_http_rejected' };
      }
      const identity = await authenticatedPortalCheck(p);
      if (!identity.connected) return { category: name, pages: 0, items: [], complete: false,
        reason: identity.reason || 'login_required' };
      const current = inspectUrl(listFrame.url());
      const currentDestination = current ? await destinationForUrl(current) : { approved: false };
      if (!currentDestination.approved) return { category: name, pages: 0, items: [], complete: false,
        reason: currentDestination.reason || 'destination_unverified' };
      currentData = await pageListData(listFrame);
      rowOffset = options.resumeCursor.offset || 0;
      }
    } catch (error) {
      return { category: name, pages: 0, items: [], complete: false,
        reason: navigationFailure(error, resume.u.href).code };
    }
  }
  const firstUrl = safeUrl(listFrame.url());
  const visited = new Set(firstUrl ? [firstUrl.u.href] : []);
  const items = new Map();
  let pages = 0, complete = true, reason = null, totalPages = null, unknownDates = 0, unverifiedLinks = 0;
  let lastShape = null, rangeBoundary = null, deferredEntries = 0;
  pageLoop: while ((currentData || next || nextDom) && pages < options.pageLimit && items.size < options.itemLimit && !currentBudget?.exceeded) {
    if (!currentData) {
      if (nextDom) {
        const moved = await moveElementNext({ page: p, frame: listFrame }, nextDom.page);
        if (moved.error) { complete = false; reason = moved.error; break; }
        currentData = moved.data;
        nextDom = null;
      } else {
      const safe = safeUrl(next);
      const destination = safe ? await destinationForUrl(safe) : { approved: false };
      if (!safe || !destination.approved || visited.has(safe.u.href)) { complete = false; reason = 'pagination_unverified_or_cycle'; break; }
      visited.add(safe.u.href);
      try {
        const response = await listFrame.goto(safe.u.href, { waitUntil: 'domcontentloaded', timeout: 25000 });
        if (response && [401, 403].includes(response.status())) { complete = false; reason = 'portal_http_rejected'; break; }
      }
      catch (error) { complete = false; reason = navigationFailure(error, safe.u.href).code; break; }
      if (options.delayMs) await p.waitForTimeout(options.delayMs);
      const identity = await authenticatedPortalCheck(p);
      if (!identity.connected) { complete = false; reason = identity.reason || 'login_required'; break; }
      const frameUrl = inspectUrl(listFrame.url());
      const frameDestination = frameUrl ? await destinationForUrl(frameUrl) : { approved: false };
      if (!frameDestination.approved) { complete = false; reason = frameDestination.reason || 'destination_unverified'; break; }
      currentData = await pageListData(listFrame);
      }
    }
    const data = currentData;
    lastShape = data.structure;
    currentData = null;
    pages += 1; totalPages ||= data.totalPages;
    if (options.dateFrom && data.undatedCandidateCount) unknownDates += data.undatedCandidateCount;
    if (data.looksLogin) { complete = false; reason = 'login_required'; break; }
    if (!data.rows.length && !data.nextHref && !data.hasPager && !data.totalPages) { complete = false; reason = 'list_structure_unrecognized'; break; }
    const currentPageUrl = safeUrl(listFrame.url());
    if (!currentPageUrl) { complete = false; reason = 'portal_url_invalid'; break; }
    const pageCursor = offset => ({ url: currentPageUrl.u.href, offset,
      ...(data.structure.element_pager?.recognized ? { page_number: data.currentPage } : {}) });
    let startOffset = rowOffset;
    rowOffset = 0;
    if (options.resumeCursor?.entry_title_sha256) {
      const matches = data.rows.map((row,index) => ({index,
        digest:crypto.createHash('sha256').update(row.title).digest('hex')}))
        .filter(row=>row.digest===options.resumeCursor.entry_title_sha256);
      if(matches.length!==1) {
        if (matches.length > 1 || !options.retryOnly) {
          complete=false;reason=matches.length>1?'gap_identity_ambiguous':'retry_entry_moved';continuation=options.resumeCursor;break;
        }
        const binding = {page:p,frame:listFrame};
        const relocated = await locateMovedNotice({titleHash:options.resumeCursor.entry_title_sha256,
          dateFrom:options.dateFrom,dateTo:options.dateTo,
          first:()=>restoreListPage(binding,options.resumeCursor.url,1),
          next:number=>moveElementNext(binding,number),
          stopped:()=>currentBudget?.exceeded||currentBudget?.cancelled||Date.now()>=currentBudget?.deadlineAt});
        if(relocated.error) {complete=false;reason=relocated.error;continuation=options.resumeCursor;break;}
        const restored=await restoreListPage(binding,options.resumeCursor.url,relocated.match.page);
        const offset=restored.error?null:matchRelocatedNotice(restored.data,relocated.match,options.resumeCursor.entry_title_sha256);
        if(offset===null) {complete=false;reason=restored.error||'retry_entry_moved';continuation=options.resumeCursor;break;}
        // Re-enter the regular row selection with freshly checked descriptors.
        currentData=restored.data;
        rowOffset=offset;
        pages--;
        continue;
      }
      startOffset=matches[0].index;
    }
    if (startOffset > data.rows.length) { complete = false; reason = 'resume_cursor_invalid'; break; }
    for (let rowIndex = startOffset; rowIndex < data.rows.length; rowIndex++) {
      const row = data.rows[rowIndex];
      const scriptEntry = row.entry_kind === 'script' && row.descriptor?.version === 1;
      const parsed = safeUrl(scriptEntry ? listFrame.url() : row.href);
      const destination = parsed ? await destinationForUrl(parsed) : { approved: false, reason: 'destination_scope_denied' };
      if (!parsed || !destination.approved) { blockedCount++; unverifiedLinks++; continue; }
      const normalized = scriptEntry ? null : parsed.u.href.split('#')[0];
      const matches = [...row.rowText.matchAll(/(20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}(?:\s*日)?)/g)];
      const firstPublishedAt = scriptEntry
        ? parseDate(row.descriptor.firstPublishedAtRaw || '')
        : matches.length === 1 ? parseDate(matches[0][1]) : null;
      const latestPublishedAt = scriptEntry ? parseDate(row.descriptor.latestPublishedAtRaw || '') : null;
      const publishedAt = latestPublishedAt || parseDate(row.descriptor?.listPublishedAtRaw || '') || firstPublishedAt;
      const verifiedPublicationDate = parseDate(row.descriptor?.listPublishedAtRaw || '') || latestPublishedAt;
      const enumerationStart = options.listDateFrom || options.dateFrom;
      if (confirmedDescendingBoundary({order:options.publicationOrder,dateFrom:enumerationStart,
        publicationDate:verifiedPublicationDate})) {
        rangeBoundary = {page_number:data.currentPage,offset:rowIndex,published_at:verifiedPublicationDate,
          order:'desc',confirmation:'user_2026-10-22'};
        next = null; nextDom = null; totalPages = null;
        break pageLoop;
      }
      // Anchorless script cards may show more than one unlabeled date. Keep the
      // locator when it is unique, but defer date meaning to the clicked detail
      // metadata; the body read decides the range and records first/latest.
      if (!publishedAt && !(scriptEntry && matches.length > 0)) unknownDates += 1;
      if (enumerationStart && publishedAt && (publishedAt < enumerationStart || publishedAt > options.dateTo)) {
        if (options.retryOnly) break;
        continue;
      }
      const gapDecision=deferredEntryDecision(data.rows,row,options.skipTitleHashes);
      if(gapDecision!=='read') {
        if(gapDecision==='ambiguous') {
          complete=false;reason='gap_identity_ambiguous';continuation=pageCursor(rowIndex);break pageLoop;
        }
        deferredEntries++;continue;
      }
      if (items.size >= options.itemLimit) {
        continuation = pageCursor(rowIndex);
        complete = false; reason = 'item_limit'; break;
      }
      const identity = scriptEntry ? `script\n${name}\n${row.rowText}` : normalized;
      const id = crypto.createHash('sha256').update(`${PORTAL_HOST}\n${identity}`).digest('hex').slice(0, 32);
      const entry = { id, category: name, title: row.title, url: normalized, list_published_at: publishedAt,
        first_published_at: firstPublishedAt, latest_published_at: latestPublishedAt,
        list_fingerprint: crypto.createHash('sha256').update(row.rowText).digest('hex') };
      if (scriptEntry) scriptNoticeEntries.set(id, { binding: { page: p, frame: listFrame },
        descriptor: row.descriptor, listUrl: parsed.u.href,
        listPageNumber: data.structure.element_pager?.recognized ? data.currentPage : null });
      else noticeLinks.set(id, normalized);
      noticeMetadata.set(id, entry); items.set(id, entry);
      noticeListCursors.set(id, {...pageCursor(rowIndex),
        entry_title_sha256:crypto.createHash('sha256').update(row.title).digest('hex')});
      // A targeted reread is bound again to the stored source fingerprint in
      // Python. Stop after locating its normal-click descriptor instead of
      // enumerating unrelated pages before opening the selected notice.
      if (options.stopTitle && row.title.replace(/\s+/g, ' ').trim() === options.stopTitle) {
        next = null; nextDom = null; totalPages = null;
        break pageLoop;
      }
      if (items.size >= options.itemLimit && rowIndex + 1 < data.rows.length) {
        continuation = pageCursor(rowIndex + 1);
        complete = false; reason = 'item_limit'; break;
      }
    }
    if (continuation) break;
    const pageNum = Number(data.currentPage || pages);
    const parsedNext = data.nextHref ? safeUrl(data.nextHref) : null;
    const nextDestination = parsedNext ? await destinationForUrl(parsedNext) : { approved: false };
    const nextAllowed = Boolean(parsedNext && nextDestination.approved);
    const decision = paginationDecision({ currentPage: pageNum, totalPages: data.totalPages,
      nextHref: data.nextHref, nextDom: data.nextDom, nextDisabled: data.nextDisabled, nextAllowed,
      nextSeen: Boolean(parsedNext && visited.has(parsedNext.u.href)), pageLimit: options.pageLimit,
      pagesSeen: pages,
      listedOnPage: data.rows.length, totalItems: data.totalItems,
      scanLimited: Boolean(data.structure.scan_limited) });
    if (items.size >= options.itemLimit && (decision.next || decision.nextDom)) {
      continuation = decision.nextDom ? { url: currentPageUrl.u.href, offset: 0, page_number: data.currentPage + 1 }
        : { url: decision.next, offset: 0 };
      complete = false; reason = 'item_limit'; break;
    }
    next = decision.next;
    nextDom = decision.nextDom || null;
    if (!decision.complete) {
      complete = false; reason = decision.reason;
      if (decision.reason === 'page_limit' && parsedNext && nextAllowed && !visited.has(parsedNext.u.href)) {
        continuation = { url: parsedNext.u.href, offset: 0 };
      } else if (decision.reason === 'page_limit' && decision.nextDom) {
        continuation = { url: currentPageUrl.u.href, offset: 0, page_number: data.currentPage + 1 };
      }
      break;
    }
  }
  if ((next || nextDom || (totalPages && totalPages > pages)) && pages >= options.pageLimit) { complete = false; reason ||= 'page_limit'; }
  if (currentBudget?.exceeded) { complete = false; reason = 'request_limit'; }
  if (unknownDates) { complete = false; reason ||= 'publication_or_entry_unrecognized'; }
  if (unverifiedLinks) { complete = false; reason ||= 'unverified_notice_origin'; }
  return { category: name, pages, total_pages: totalPages, items: [...items.values()], complete, reason,
    stage: complete ? null : 'list_parse',
    next_cursor: continuation,
    range_boundary: rangeBoundary, deferred_entries:deferredEntries,
    diagnostics: !complete && lastShape ? safeListDiagnostics(lastShape) : null,
    unknown_dates: unknownDates, unverified_links: unverifiedLinks };
}

async function readScriptEntry(id, { requireIdentity = true, keepDetailOpen = false } = {}) {
  const entry = scriptNoticeEntries.get(id);
  if (!entry || !pageFrameBound(entry.binding)) throw Object.assign(new Error('stale'), { code: 'entry_locator_stale_or_ambiguous' });
  if (entry.listPageNumber) {
    const restored = await restoreListPage(entry.binding, entry.listUrl, entry.listPageNumber);
    if (restored.error) throw Object.assign(new Error('list restore'), { code: restored.error });
  }
  let result;
  if (currentBudget) currentBudget.metrics.detail_clicks++;
  try { result = await clickAndReadScriptNotice({ ...entry.binding, descriptor: entry.descriptor,
    timeoutMs: 25000,
    authorize: async raw => {
      const parsed = safeUrl(raw);
      return parsed ? destinationForUrl(parsed) : { approved: false, reason: 'destination_scope_denied' };
    }, blocked: () => blockedCount, decisionForRequest:request=>requestDecisions.get(request)||null }); }
  finally { if (pageFrameBound(entry.binding)) page = entry.binding.page; }
  const stable = await noticeDetailSource({ initialUrl: entry.listUrl, finalUrl: result.finalUrl,
    canonical: result.data.canonical,
    authorize: async raw => { const source = safeUrl(raw); return source ? destinationForUrl(source) : { approved: false }; } });
  // A shared list URL is not an individual notice identity. Never fabricate a
  // detail URL or merge multiple modal notices into that URL in PostgreSQL.
  if (requireIdentity && !stable) throw Object.assign(new Error('identity'), { code: 'notice_detail_identity_unconfirmed' });
  if (stable) noticeLinks.set(id, stable);
  const inventory = await result.frame.evaluate(scanContentAssets, { expectedTitle: noticeMetadata.get(id)?.title || result.data.title, referenceBody: result.data.body });
  result.data.content_assets = inventory.items;
  result.data.content_assets_complete = inventory.complete;
  if (!keepDetailOpen) {
    if (result.popup) await result.page.close();
    else if (result.finalUrl !== entry.listUrl) {
      try { await entry.binding.page.goBack({ waitUntil: 'domcontentloaded', timeout: 15000 }); }
      catch { /* the next entry is revalidated and fails closed if stale */ }
    }
    if (!entry.binding.page.isClosed()) page = entry.binding.page;
  }
  return { ...result, source_url: stable, source_identity_valid: Boolean(stable) };
}

async function readNotice(id) {
  const scripted = scriptNoticeEntries.has(id) ? await readScriptEntry(id) : null;
  const url = scripted?.source_url || noticeLinks.get(id);
  const safe = url && safeUrl(url);
  if (!safe || !noticeMetadata.has(id)) throw Object.assign(new Error('unavailable'), { code: 'notice_not_in_current_results' });
  const destination = await destinationForUrl(safe);
  if (!destination.approved) throw Object.assign(new Error('unavailable'), { code: destination.reason || 'destination_unverified' });
  const p = scripted ? scripted.page : await ensurePage();
  if (!scripted) try {
    const response = await p.goto(safe.u.href, { waitUntil: 'domcontentloaded', timeout: 25000 });
    if (response && [401, 403].includes(response.status())) throw Object.assign(new Error('unavailable'), { code: 'portal_http_rejected' });
  }
  catch (error) { throw Object.assign(new Error('unavailable'), { code: navigationFailure(error, safe.u.href).code }); }
  if (!scripted) {
    const status = await authenticatedPortalCheck(p);
    if (!status.connected) throw Object.assign(new Error('unavailable'), { code: status.reason || 'login_required' });
  }
  const data = scripted ? scripted.data : await p.evaluate(limit => {
    const clean = value => (value || '').replace(/\u00a0/g, ' ').replace(/[\t\f\v ]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim();
    const candidates = [...document.querySelectorAll('article,main,[role="main"],[class*="content" i],[id*="content" i],[class*="article" i],[class*="detail" i]')]
      .map(el => ({ el, text: clean(el.innerText || ''), links: el.querySelectorAll('a[href]').length }))
      .filter(x => x.text.length >= 100 && x.text.length <= limit)
      .sort((a,b) => (b.text.length - b.links * 80) - (a.text.length - a.links * 80));
    const chosen = candidates[0]?.el || document.body;
    const body = clean(chosen.innerText || '').slice(0, limit + 1);
    const title = clean(document.querySelector('h1')?.innerText || document.querySelector('meta[property="og:title"]')?.content || document.title || '').slice(0, 300);
    const header = clean((document.body?.innerText || '').slice(0, 3000));
    const deptMatch = header.match(/(?:发布部门|发布单位|发布机构|来源)\s*[：:]\s*([^\n]{2,80})/);
    const labeled = [...document.querySelectorAll('time[datetime],*[class*="time" i],*[class*="date" i],*[class*="meta" i],*')]
      .slice(0, 3000).map(el => ({ text: clean(el.innerText || el.textContent || ''), datetime: el.getAttribute('datetime') || '' }))
      .filter(x => x.text && x.text.length <= 250);
    const dateRows = labeled.map(x => `${x.text} ${x.datetime}`).join('\n').slice(0, 30000);
    const datetimeValues = labeled.map(x => x.datetime).filter(Boolean);
    const attachments = [...chosen.querySelectorAll('a[href]')].map(a => a.href).filter(h => /\.pdf(?:$|[?#])/i.test(h));
    return { title, body, department: deptMatch?.[1]?.trim() || null,
      date_rows: `${dateRows}\n${datetimeValues.slice(0, 20).join('\n')}`, attachments,
      looksLogin: !!document.querySelector('input[type="password"]') };
  }, NOTICE_LIMIT);
  if (!scripted) {
    const inventory = await p.evaluate(scanContentAssets, { expectedTitle: noticeMetadata.get(id)?.title || data.title, referenceBody: data.body });
    data.content_assets = inventory.items; data.content_assets_complete = inventory.complete;
  }
  if (data.looksLogin || data.body.length > NOTICE_LIMIT || (data.body.length < 80 && !data.content_assets?.length)) throw Object.assign(new Error('unavailable'), { code: 'notice_structure_unrecognized' });
  const metadata = noticeMetadata.get(id) || {};
  const dates = extractPublicationDates(data.date_rows);
  const attachments = [];
  let rejectedAttachments = 0;
  for (const href of data.attachments) {
    const item = safeUrl(href);
    const allowed = item ? await destinationForUrl(item) : { approved: false };
    if (item && allowed.approved) attachments.push(item.u.href);
    else rejectedAttachments++;
  }
  const hasInventoriedImages = Array.isArray(data.content_assets) && data.content_assets.some(item => item.kind === 'image' || item.kind === 'inline_image');
  const inlineImages = hasInventoriedImages ? 0 : (Number(data.inline_images_not_read) || 0);
  return { id, title: metadata.title || data.title,
    body: data.body + (inlineImages ? `\n[正文内有 ${inlineImages} 张图片尚未读取；以上文字不包含图片内容。]` : ''), url: safe.u.href,
    category: metadata.category || null, department: data.department,
    list_published_at: metadata.list_published_at || null,
    first_published_at: dates.first_published_at, latest_published_at: dates.latest_published_at,
    first_published_at_raw: dates.first_published_at_raw, latest_published_at_raw: dates.latest_published_at_raw,
    attachments, rejected_attachments: rejectedAttachments,
    content_assets: data.content_assets || [], content_assets_complete: data.content_assets_complete === true,
    inline_images_not_read: inlineImages,
    entry_title_sha256:crypto.createHash('sha256').update(metadata.title||data.title).digest('hex') };
}

async function withBudget(request, work) {
  if (currentBudget) throw Object.assign(new Error('busy'), { code: 'collector_busy' });
  currentBudget = { limit: requestLimit(request.requestLimit), requests: 0,
    exceeded: false, cancelled: false, pdfBytes: 0, pdfCount: 0,
    delayMs: Math.max(250, Math.min(10000, Number(request.delayMs || 1000))),
    trimAssets: request.trimAssets === true, deadlineAt: Number(request.deadlineAt) || Infinity,
    metrics: { observed_by_type: {}, forwarded_by_type: {}, omitted_by_type: {}, navigation_requests: 0,
      homepage_navigations: 0, list_restore_navigations: 0, verified_list_reuses: 0, detail_clicks: 0 } };
  requestCounter = 0;
  const beforeBlocked = blockedCount;
  try {
    const data = await work();
    return { ...data, request_metrics: currentBudget.metrics, request_count: currentBudget.requests, request_limit: currentBudget.limit,
      request_limit_hit: currentBudget.exceeded, cancelled: currentBudget.cancelled,
      blocked_destination_count: blockedCount - beforeBlocked };
  } finally { currentBudget = null; }
}

const diagnosticErrorCodes = new Set([
  'browser_disconnected', 'browser_closed', 'page_frame_binding_lost', 'login_required',
  'available', 'not_found', 'not_actionable',
  'portal_access_not_confirmed', 'destination_unverified', 'destination_scope_denied',
  'destination_address_unsafe', 'destination_dns_changed', 'dns_resolution_failed',
  'destination_connect_failed', 'proxy_authentication_failed', 'proxy_connection_failed',
  'proxy_tunnel_failed', 'tls_certificate_invalid', 'portal_http_rejected', 'navigation_timeout',
  'navigation_failed', 'portal_structure_unrecognized', 'entry_locator_stale_or_ambiguous',
  'list_scan_limited', 'list_structure_unrecognized', 'normal_click_failed', 'entry_target_not_found'
]);
const diagnosticStages = new Set([
  'identity', 'current_binding', 'page_binding', 'navigation_ready', 'category_candidate',
  'category_candidates', 'more_candidate', 'more_click', 'list_wait', 'list_parse'
]);

function safeDiagnosticCode(value, fallback = 'portal_structure_unrecognized') {
  return diagnosticErrorCodes.has(value) ? value : fallback;
}

async function diagnoseTimeSyncEntry(category = '校发通知') {
  if (currentBudget) return { stage: 'current_binding', error_code: 'collector_busy' };
  return withBudget({ requestLimit: 60, delayMs: 250 }, async () => {
    const openPages = context?.pages().filter(item => !item.isClosed()) || [];
    let p = null;
    try { p = await ensurePage(); }
    catch (error) { return { stage: 'current_binding', error_code: safeDiagnosticCode(error?.code, 'page_frame_binding_lost'),
      current_binding: { page_count: openPages.length, current_page_bound: false,
        approved_frame_count: 0, frame_unique: false } }; }
    const currentFrames = p ? p.frames().filter(frame => {
      const parsed = safeUrl(frame.url());
      return Boolean(parsed && isCampusHost(parsed.host) && hasApprovedHost(parsed.host));
    }) : [];
    const currentBound = Boolean(p && context?.pages().includes(p));
    const result = {
      stage: 'current_binding', error_code: null,
      current_binding: { page_count: openPages.length, current_page_bound: currentBound,
        approved_frame_count: currentFrames.length, frame_unique: currentFrames.length === 1 }
    };
    if (!currentBound) return { ...result, error_code: 'page_frame_binding_lost' };

    const destination = await destinationForUrl(inspectUrl(PORTAL_URL));
    if (!destination.approved) return { ...result, stage: 'navigation_ready',
      navigation_ready: { attempted: false, ready: false, approved_frame_count: 0 },
      error_code: safeDiagnosticCode(destination.reason, 'destination_unverified') };
    let navigationError = null;
    try {
      const response = await p.goto(PORTAL_URL, { waitUntil: 'domcontentloaded', timeout: 20000 });
      if (response && [401, 403].includes(response.status())) navigationError = 'portal_http_rejected';
    } catch (error) { navigationError = navigationFailure(error, PORTAL_URL).code; }
    if (!navigationError) {
      for (let attempt = 0; attempt < 20; attempt++) {
        if (p.isClosed() || !context?.pages().includes(p)) { navigationError = 'page_frame_binding_lost'; break; }
        let readyState = 'loading';
        try { readyState = await p.evaluate(() => document.readyState); } catch { /* bounded readiness poll */ }
        const approvedCount = p.frames().filter(frame => {
          const parsed = safeUrl(frame.url());
          return Boolean(parsed && isCampusHost(parsed.host) && hasApprovedHost(parsed.host));
        }).length;
        if (['interactive', 'complete'].includes(readyState) && approvedCount > 0) break;
        if (attempt === 19) navigationError = 'navigation_timeout';
        else await p.waitForTimeout(250);
      }
    }
    let readyState = 'loading';
    try { readyState = await p.evaluate(() => document.readyState); } catch { /* closed page */ }
    const approvedFrameCount = p.isClosed() ? 0 : p.frames().filter(frame => {
      const parsed = safeUrl(frame.url());
      return Boolean(parsed && isCampusHost(parsed.host) && hasApprovedHost(parsed.host));
    }).length;
    const identity = navigationError ? null
      : await authenticatedPortalCheck(p, { requirePortalHost: true });
    if (identity && !identity.connected) navigationError = identity.reason || 'portal_access_not_confirmed';
    result.navigation_ready = { attempted: true,
      ready: !navigationError && ['interactive', 'complete'].includes(readyState) && approvedFrameCount > 0,
      ready_state: ['loading', 'interactive', 'complete'].includes(readyState) ? readyState : 'loading',
      approved_frame_count: approvedFrameCount,
      identity: identity?.connected ? 'confirmed' : identity?.login_required ? 'login_required' : identity ? 'failed' : 'not_checked' };
    if (navigationError) return { ...result, stage: 'navigation_ready',
      error_code: safeDiagnosticCode(navigationError, 'navigation_failed') };

    let resolved;
    let found;
    try { found = await waitForUniqueCategorySource({ page: p, category,
      resolve: async current => { resolved = await resolveCategoryActions(current); return resolved; },
      isBound: pageFrameBound, recognizedList: recognizedListCategory }); }
    catch { return { ...result, stage: 'category_candidates', error_code: 'portal_structure_unrecognized' }; }
    result.category_candidates = resolved.categories.map(item => ({
      category: item.name, candidate_count: item.candidate_count,
      visible_match_count: item.visible_match_count, frame_count: item.frame_count,
      more_candidate_count: item.more_candidate_count,
      selected_kind: item.action?.kind || null,
      status: safeDiagnosticCode(item.status, item.status === 'available' ? 'available' : 'portal_structure_unrecognized')
    }));
    const school = resolved.categories.find(item => item.name === category);
    if (found.error) return { ...result, stage: found.stage, error_code: found.error,
      more_click: { candidate_count: school?.more_candidate_count || 0, attempted: false, performed: false } };
    const binding = found.source;
    if (!pageFrameBound(binding)) return { ...result, stage: 'current_binding',
      more_click: { candidate_count: school.more_candidate_count, attempted: false, performed: false },
      error_code: 'page_frame_binding_lost' };
    const opened = await openDemonstratedMoreList(binding, { delayMs: 250 },
      { category, structureOnly: true });
    const clickPerformed = opened?.evidence?.normal_click_performed === true;
    result.more_click = { candidate_count: school.more_candidate_count,
      attempted: clickPerformed || opened?.stage === 'more_click', performed: clickPerformed,
      same_page_bound: pageFrameBound(binding), same_frame_bound: pageFrameBound(binding),
      entry_method: opened?.entry_method === 'dom_normal_click' ? 'dom_normal_click' : null,
      error_code: opened?.error ? safeDiagnosticCode(opened.error) : null };
    const list = opened?.diagnostics || null;
    result.list_parse = { attempted: Boolean(list) || opened?.stage === 'list_parse' || opened?.stage === 'complete',
      parsed: opened?.stage === 'complete' || opened?.already_on_list === true,
      diagnostics: list ? safeListDiagnostics(list) : undefined,
      entry_evidence: opened?.entry_evidence ? {
        entry_target_count: opened.entry_evidence.entry_target_count || 0,
        locatable_entry_count: opened.entry_evidence.locatable_entry_count || 0,
        first_entry_locatable: opened.entry_evidence.first_entry_locatable === true,
        first_entry_target_approved: opened.entry_evidence.first_entry_target_approved === true,
        first_script_entry_locatable: opened.entry_evidence.first_script_entry_locatable === true
      } : undefined,
      error_code: opened?.error ? safeDiagnosticCode(opened.error) : null };
    if (opened?.error) return { ...result, stage: opened.stage || 'list_parse',
      error_code: safeDiagnosticCode(opened.error) };
    if (!clickPerformed) return { ...result, stage: 'list_parse', error_code: 'list_structure_unrecognized' };
    return { ...result, stage: 'complete', error_code: null };
  });
}

async function dispatch(action, body = {}) {
  if (action === 'asset-check') {
    const parsed = safeUrl(String(body.url || ''));
    if (!parsed) return { approved: false, reason: 'destination_scope_denied', destination: null };
    const decision = await resolveDestination(parsed.host, parsed.protocol, parsed.port, { allowUnapproved: true });
    return { approved: decision.approved === true, reason: decision.reason || null, destination: decision.candidate || null };
  }
  if (action === 'download-asset') {
    if (!context) return { error: 'browser_disconnected' };
    const parsed = safeUrl(String(body.url || ''));
    if (!parsed) return { error: 'destination_scope_denied' };
    const maximum = Number.isInteger(body.maximum) && body.maximum >= 1024 && body.maximum <= 32 * 1024 * 1024
      ? body.maximum : 32 * 1024 * 1024;
    const requireImage = body.requireImage === true;
    const delayMs = Number.isInteger(body.delayMs) && body.delayMs >= 250 && body.delayMs <= 10000
      ? body.delayMs : (requireImage ? 300 : 1000);
    const blacklist = new Set(Array.isArray(body.blacklistSha256)
      ? body.blacklistSha256.filter(v => typeof v === 'string' && /^[a-f0-9]{64}$/.test(v)) : []);
    return withBudget({ requestLimit: 20, delayMs, deadlineAt: Date.now() + 60000 }, async () => {
      const acquiredHosts = new Set();
      try {
        const downloaded = await boundedAssetDownload({ context, url: parsed.u.href,
          maximum, requireImage,
          authorize: async raw => {
            const safe = safeUrl(raw);
            if (!safe) return { approved: false, reason: 'destination_scope_denied' };
            if (!requireImage) return destinationForUrl(safe);
            const decision = await resolveCampusImageDownload(safe);
            if (decision.approved && decision.candidate) {
              const host = decision.candidate.host;
              const entry = ephemeralImageDestinations.get(host) || { refs: 0, candidate: decision.candidate };
              entry.candidate = decision.candidate;
              if (!acquiredHosts.has(host)) {
                entry.refs += 1;
                acquiredHosts.add(host);
              }
              ephemeralImageDestinations.set(host, entry);
            }
            return decision;
          },
          charge: async () => {
            if (currentBudget.cancelled || Date.now() >= currentBudget.deadlineAt) throw Object.assign(new Error('cancelled'), { code: 'cancelled' });
            if (++currentBudget.requests > currentBudget.limit) throw Object.assign(new Error('limit'), { code: 'request_limit' });
            await new Promise(resolve => setTimeout(resolve, currentBudget.delayMs));
          }
        });
        if (blacklist.size) {
          const digest = crypto.createHash('sha256').update(Buffer.from(downloaded.bytes, 'base64')).digest('hex');
          if (blacklist.has(digest)) {
            return { skipped: true, reason: 'media_blacklisted', sha256: digest };
          }
        }
        return downloaded;
      } finally {
        for (const host of acquiredHosts) {
          const entry = ephemeralImageDestinations.get(host);
          if (!entry) continue;
          entry.refs -= 1;
          if (entry.refs <= 0) ephemeralImageDestinations.delete(host);
        }
      }
    });
  }
  if (action === 'asset-discover') {
    const category = canonicalCategory(body.category), title = String(body.title || '').trim();
    if (!category || !title || title.length > 300) return { error: 'notice_structure_unrecognized' };
    const day = /^20\d{2}-\d{2}-\d{2}$/.test(body.date || '') ? body.date : null;
    return withBudget({ requestLimit: 200, delayMs: 1000, trimAssets: true, deadlineAt: Date.now() + 120000 }, async () => {
      await categoryDiscovery();
      const listed = await listCategory(category, { pageLimit: 20, itemLimit: 1000, requestLimit: 200,
        dateFrom: day, dateTo: day, keyword: null, stopTitle: title.replace(/\s+/g, ' ').trim() });
      const matches = listed.items.filter(item => item.title.replace(/\s+/g, ' ').trim() === title.replace(/\s+/g, ' ').trim());
      if (matches.length !== 1) return { error: 'entry_locator_stale_or_ambiguous' };
      const notice = await readNotice(matches[0].id);
      return { notice, complete: notice.content_assets_complete === true };
    });
  }
  if (action === 'connect') {
    return withBudget(body, async () => {
    try { await launch(); }
    catch (error) { lastFailure = browserLaunchDiagnostic(error); return { connected: false, login_required: false, error: 'browser_launch_failed', reason: lastFailure, browser_open: false }; }
    let status;
    try { await gotoPortal(); status = { connected: true, login_required: false, reason: null }; }
    catch (error) {
      const code = error?.code || (lastFailure && Date.now() - lastFailure.at < 120000 ? lastFailure.code : 'portal_unavailable');
      status = { connected: false, login_required: code === 'login_required', reason: code,
        stage: diagnosticStages.has(error?.stage) ? error.stage : null };
    }
    return { ...status, browser_open: Boolean(context), pending_destinations: [...pendingDestinations.values()],
      proxy_metrics: proxyMetricsSnapshot() };
    });
  }
  if (action === 'inspect-structure') {
    const inspection = await inspectStructure();
    const frames = inspection.pages.flatMap(item => item.frames);
    const loginRequired = frames.some(item => item.inspected && item.login_like);
    const portalPageFound = inspection.pages.some(item => item.portal_host_match);
    let current = null;
    try { current = await ensurePage(); } catch { /* structure response remains a sanitized observation */ }
    const resolved = !loginRequired && current ? await resolveCategoryActions(current) : { categories: [], frames: [] };
    const categoryFound = resolved.categories.some(item => item.status === 'available');
    let recognizedList = false;
    for (const frameRow of resolved.frames) {
      if (await recognizedListCategory(frameRow)) { recognizedList = true; break; }
    }
    const destinationBlocked = frames.some(item => item.inspected
      && item.category_labels?.some(label => label.locations?.some(candidate =>
        (candidate.href_present && !candidate.href_approved)
        || (candidate.target_hint_present && !candidate.target_hint_approved))));
    const connected = inspection.browser_open && portalPageFound && (categoryFound || recognizedList) && !loginRequired;
    const reason = connected ? null : loginRequired ? 'login_required'
      : !inspection.browser_open ? 'browser_disconnected'
      : !inspection.page_count ? 'browser_page_unavailable'
      : !portalPageFound ? 'portal_access_not_confirmed'
      : destinationBlocked ? 'destination_unverified'
      : 'portal_structure_unrecognized';
    return { ...inspection, connected, login_required: loginRequired, reason,
      category_candidates: resolved.categories.map(({ name, status, candidate_count, visible_match_count, frame_count }) =>
        ({ name, status, candidate_count, visible_match_count, frame_count })) };
  }
  if (action === 'status') {
    if (!context) return { connected: false, login_required: false, reason: 'browser_disconnected', browser_open: false,
      pending_destinations: [...pendingDestinations.values()], proxy_metrics: proxyMetricsSnapshot() };
    const p = await ensurePage();
    const status = await safeLoginCheck(p);
    return { ...status, browser_open: true, blocked_destination_count: blockedCount,
      pending_destinations: [...pendingDestinations.values()], proxy_metrics: proxyMetricsSnapshot() };
  }
  if (action === 'verify') {
    return withBudget(body, async () => {
    if (!context) return { connected: false, login_required: false, reason: 'browser_disconnected', browser_open: false,
      proxy_metrics: proxyMetricsSnapshot() };
    try { await gotoPortal(); return { connected: true, login_required: false, reason: null,
      browser_open: true, pending_destinations: [...pendingDestinations.values()], proxy_metrics: proxyMetricsSnapshot() }; }
    catch (error) { const code = error?.code || 'portal_unavailable'; return { connected: false, login_required: code === 'login_required',
      browser_open: true, reason: code, stage: error?.stage || null,
      pending_destinations: [...pendingDestinations.values()], proxy_metrics: proxyMetricsSnapshot() }; }
    });
  }
  if (action === 'approve-destination') {
    const result = await approveDestination(String(body.destination_id || ''));
    if (!result.approved) return result;
    return { approved: true, destination: result.destination };
  }
  if (action === 'disconnect') {
    if (context) await context.close().catch(() => {});
    context = null; page = null; browserStatus = 'disconnected'; categoryActions.clear(); noticeLinks.clear(); noticeMetadata.clear(); noticeListCursors.clear(); scriptNoticeEntries.clear();
    return { connected: false, browser_open: false, profile_preserved: true };
  }
  if (action === 'clear') return { error: 'profile_clear_disabled', profile_preserved: true };
  if (action === 'discover') return { ...await categoryDiscovery(), pending_destinations: [...pendingDestinations.values()] };
  if (action === 'diagnose-time-sync-entry') {
    if (!context) return { stage: 'current_binding', error_code: 'browser_disconnected' };
    try { return await diagnoseTimeSyncEntry(canonicalCategory(body.category) || '校发通知'); }
    catch { return { stage: 'current_binding', error_code: 'portal_structure_unrecognized' }; }
  }
  if (action === 'verify-entry') {
    return replayDemonstratedEntry({
      discover: async () => {
        const currentPage = await ensurePage();
        const identity = await authenticatedPortalCheck(currentPage, { requirePortalHost: true });
        if (!identity.connected) return {
          stage: 'identity',
          evidence: { identity: 'failed', candidate_count: 0, page_frame_bound: false,
            uia_probe: 'not_run', invoke_attempted: false },
          categories: [{ name: '校发通知', status: identity.reason }]
        };
        const frames = await inspectApprovedCategoryFrames(currentPage);
        const listFrames = [];
        for (const frameRow of frames) {
          if (await recognizedListCategory(frameRow) === '校发通知') listFrames.push(frameRow);
        }
        if (listFrames.length === 1 && pageFrameBound({ page: currentPage, frame: listFrames[0].frame })) {
          return {
            binding: { page: currentPage, frame: listFrames[0].frame },
            stage: 'page_binding',
            evidence: { identity: 'confirmed', candidate_count: 1, page_frame_bound: true,
              uia_probe: 'not_run', invoke_attempted: false },
            categories: [{ name: '校发通知', status: 'available' }]
          };
        }
        if (listFrames.length > 1) {
          return {
            stage: 'page_binding',
            evidence: { identity: 'confirmed', candidate_count: listFrames.length,
              page_frame_bound: false, uia_probe: 'not_run', invoke_attempted: false },
            categories: [{ name: '校发通知', status: 'page_frame_binding_lost' }]
          };
        }
        const resolved = await resolveCategoryActions(currentPage, frames);
        const school = resolved.categories.find(item => item.name === '校发通知');
        if (school?.status !== 'available' || !school.action) return {
          stage: 'category_candidate',
          evidence: { identity: 'confirmed', candidate_count: school?.candidate_count || 0,
            page_frame_bound: false, uia_probe: 'not_run', invoke_attempted: false },
          categories: [{ name: '校发通知', status: school?.status || 'not_found' }]
        };
        const binding = { page: currentPage, frame: school.action.frame };
        if (!pageFrameBound(binding)) return {
          stage: 'page_binding', evidence: { identity: 'confirmed', candidate_count: 1,
            page_frame_bound: false, uia_probe: 'not_run', invoke_attempted: false },
          categories: [{ name: '校发通知', status: 'page_frame_binding_lost' }]
        };
        return {
          binding,
          stage: 'page_binding',
          evidence: { identity: 'confirmed', candidate_count: school.candidate_count, page_frame_bound: true,
            uia_probe: 'not_run', invoke_attempted: false },
          categories: [{ name: '校发通知', status: 'available' }]
        };
      },
      openCurrentPage: async binding => {
        return openDemonstratedMoreList(binding, { delayMs: 250 },
          { category: '校发通知', structureOnly: true });
      }
    });
  }
  if (action === 'verify-script-notice') {
    if (currentBudget) return { error: 'collector_busy' };
    return withBudget({ requestLimit: 60, delayMs: 250 }, async () => {
      const p = await ensurePage();
      const identity = await authenticatedPortalCheck(p, { requirePortalHost: true });
      if (!identity.connected) return { error: identity.reason };
      const candidates = [];
      const checks = [];
      for (const frame of p.frames()) {
        const source = safeUrl(frame.url());
        if (!source || !(await destinationForUrl(source)).approved) continue;
        const data = await pageListData(frame, { maxRows: 1000 });
        const entries = data.rows.filter(row => row.entry_kind === 'script');
        checks.push({ script_entry_count: entries.length, unparsed_script_count: data.structure.unparsed_script_count || 0,
          ambiguous_script_count: data.structure.ambiguous_script_count || 0,
          dated_row_count: data.structure.dated_semantic_row_count, scan_limited: Boolean(data.structure.scan_limited) });
        if (entries.length && !data.structure.scan_limited) candidates.push({ frame, entries });
      }
      if (candidates.length !== 1) return { readable: false, reason: 'entry_locator_stale_or_ambiguous',
        candidate_frames: candidates.length, frame_checks: checks };
      const selectedIndex = Number.isInteger(body.index) ? body.index : 0;
      const selected = candidates[0].entries[selectedIndex];
      if (!selected || selectedIndex < 0 || selectedIndex >= 1000) return { error: 'entry_target_not_found' };
      const summary = { script_entry_count: candidates[0].entries.length, selected_index: selectedIndex,
        entry_locatable: true, normal_click_performed: false, detail_read: false };
      if (body.read !== true) return summary;
      const id = crypto.createHash('sha256').update(`script\n校发通知\n${selected.rowText}`).digest('hex').slice(0, 32);
      scriptNoticeEntries.set(id, { binding: { page: p, frame: candidates[0].frame },
        descriptor: selected.descriptor, listUrl: candidates[0].frame.url() });
      noticeMetadata.set(id, { title: selected.title, category: '校发通知', list_published_at: parseDate(selected.descriptor.dateText) });
      let result;
      try { result = await readScriptEntry(id, { requireIdentity: false, keepDetailOpen: true }); }
      catch (error) {
        const known = ['unverified_destination_blocked', 'navigation_failed', 'login_required',
          'notice_detail_unrecognized', 'notice_detail_ambiguous', 'destination_scope_denied',
          'entry_locator_stale_or_ambiguous'];
        const diagnostics = error.diagnostics || {};
        return { ...summary, reason: known.includes(error.code) ? error.code : 'notice_detail_unrecognized',
          normal_click_performed: diagnostics.normal_click_performed === true,
          navigation_failed: diagnostics.navigation_failed === true,
          blocked_request_delta: Number(diagnostics.blocked_request_delta || 0),
          popup_count: Number(diagnostics.popup_count || 0),
          inspected_frames: Number(diagnostics.inspected_frames || 0),
          detail_failure: ['login_required', 'detail_scan_limited', 'detail_title_mismatch',
            'notice_structure_unrecognized'].includes(diagnostics.last_reason) ? diagnostics.last_reason : null,
          persistence_performed: false };
      }
      const dates = extractPublicationDates(result.data.date_rows);
      return { ...summary, normal_click_performed: result.normal_click === true, detail_read: true,
        title_matched: result.data.title === selected.title, body_character_count: result.data.body.length,
        body_sha256: crypto.createHash('sha256').update(result.data.body).digest('hex'),
        source_identity_valid: result.source_identity_valid,
        first_date_present: Boolean(dates.first_published_at), latest_date_present: Boolean(dates.latest_published_at),
        department_present: Boolean(result.data.department), persistence_performed: false };
    });
  }
  if (action === 'capture-one') {
    if (currentBudget) return { error: 'collector_busy' };
    const category = canonicalCategory(body.category);
    const selectedIndex = body.index === undefined ? 0 : body.index;
    if (!category || !categories.includes(category) || !Number.isInteger(selectedIndex) || selectedIndex < 0 || selectedIndex > 999)
      return { error: 'notice_structure_unrecognized' };
    return withBudget({ requestLimit: 60, delayMs: 250, deadlineAt: Date.now() + 60000 }, async () => {
      const p = await ensurePage();
      const identity = await authenticatedPortalCheck(p, { requirePortalHost: true });
      if (!identity.connected) return { error: identity.reason };
      const candidates = [];
      const categoryChecks = [];
      for (const frame of p.frames()) {
        const source = safeUrl(frame.url());
        if (!source || !(await destinationForUrl(source)).approved) continue;
        const data = await pageListData(frame, { maxRows: 1000 });
        if (data.structure.scan_limited) continue;
        const entries = data.rows.filter(row => row.entry_kind === 'script' && row.category_from_dom === category);
        categoryChecks.push({ scan_limited: Boolean(data.structure.scan_limited),
          script_count: data.rows.filter(row => row.entry_kind === 'script').length,
          categorized_count: data.rows.filter(row => row.category_from_dom).length,
          selected_category_count: entries.length });
        if (entries.length) candidates.push({ frame, entries });
      }
      if (body.inspect === true) return { candidate_frames: candidates.length, frame_checks: categoryChecks };
      if (candidates.length !== 1) return { error: 'entry_locator_stale_or_ambiguous' };
      const selected = candidates[0].entries[selectedIndex];
      if (!selected) return { error: 'entry_target_not_found' };
      const id = crypto.createHash('sha256').update(`${PORTAL_HOST}\nscript\n${category}\n${selected.rowText}`).digest('hex').slice(0, 32);
      scriptNoticeEntries.set(id, { binding: { page: p, frame: candidates[0].frame },
        descriptor: selected.descriptor, listUrl: candidates[0].frame.url() });
      noticeMetadata.set(id, { title: selected.title, category,
        list_published_at: parseDate(selected.descriptor.dateText) });
      const notice = await readNotice(id);
      return { notices: [notice], failures: [], complete: true, category,
        scope: 'single_visible_notice', category_coverage_complete: false,
        attachment_content_read: false };
    });
  }
  if (action === 'capture-list') {
    if (currentBudget) return { error: 'collector_busy' };
    const category = canonicalCategory(body.category);
    if (!category || !Number.isInteger(body.limit) || body.limit < 2 || body.limit > 20)
      return { error: 'notice_structure_unrecognized' };
    return withBudget({ requestLimit: 400, delayMs: 300 }, async () => {
      // Match status/discover and production sync: bind one authenticated portal
      // page after navigation readiness before resolving any category controls.
      let p;
      try { p = await gotoPortal(); }
      catch (error) { return { error: safeDiagnosticCode(error?.code), stage: error?.stage || 'navigation_ready' }; }
      const found = await waitForUniqueCategorySource({ page: p, category,
        resolve: resolveCategoryActions, isBound: pageFrameBound, recognizedList: recognizedListCategory });
      if (found.error) return found;
      const source = found.source;
      const categoryEvidence = found.category_evidence;
      const opened = await openDemonstratedMoreList(source, { delayMs: 300 }, { category });
      if (opened.error) return { error: opened.error, stage: opened.stage,
        category_evidence: categoryEvidence, diagnostics: opened.diagnostics,
        evidence: opened.evidence };
      const data = opened.data;
      const entries = data.rows.filter(row => row.entry_kind === 'script');
      if ((!entries.length && data.totalItems !== 0) || data.structure.scan_limited) return { error: 'notice_structure_unrecognized' };
      if (body.inspect === true) return { list_ready: true, listed_count: entries.length,
        date_field_shapes: await opened.frame.evaluate(() => {
          const counts = new Map();
          for (const row of [...document.querySelectorAll('li,tr,article,[role="listitem"]')].slice(0, 1000)) {
            for (const node of row.querySelectorAll('*')) {
              const text = (node.innerText || '').trim();
              if (node.children.length || !/^20\d{2}[-/.年]\s*\d{1,2}[-/.月]\s*\d{1,2}(?:日)?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$/.test(text)) continue;
              const shape = JSON.stringify({tag: node.tagName.toLowerCase(),
                classes: [...node.classList].filter(value => /^[a-zA-Z_-]{1,40}$/.test(value)).sort(),
                time_tag: node.tagName === 'TIME', datetime_attribute: node.hasAttribute('datetime'),
                first_label: /首次|最初/.test(node.getAttribute('title') || node.getAttribute('aria-label') || ''),
                latest_label: /最新|更新|修改/.test(node.getAttribute('title') || node.getAttribute('aria-label') || '')});
              counts.set(shape, (counts.get(shape) || 0) + 1);
            }
          }
          return [...counts.entries()].slice(0, 12).map(([shape,count]) => ({...JSON.parse(shape),count}));
        }),
        range_controls: await opened.frame.evaluate(() => ({
          date_inputs: document.querySelectorAll('input[type="date"]').length,
          date_picker_inputs: document.querySelectorAll('.el-date-editor input').length,
          date_range_inputs: document.querySelectorAll('.el-date-range-picker input,.el-range-input').length,
          date_labelled_inputs: [...document.querySelectorAll('input')].filter(node =>
            /日期|时间|开始|结束/.test(node.getAttribute('placeholder') || node.getAttribute('aria-label') || '')).length
        })),
        already_on_list: Boolean(opened.already_on_list), scope: 'current_list_page',
        scroll_probe: body.probe_scroll === true
          ? await inspectListScroll({ page: opened.page, frame: opened.frame }, data.rows.length) : undefined,
        next_probe: body.probe_next === true ? await (async () => {
          const beforeUrl = opened.frame.url();
          const result = await moveElementNext({ page: opened.page, frame: opened.frame }, data.currentPage);
          return result.error ? { error: result.error } : { current_page: result.data.currentPage,
            listed_count: result.data.rows.length, next_disabled: result.data.nextDisabled,
            url_changed: opened.frame.url() !== beforeUrl };
        })() : undefined,
        pagination_evidence: { total_item_count_present: Boolean(data.structure.total_item_count_present),
          dom: data.structure.pagination_dom,
          total_item_count: data.totalItems, listed_on_page: data.rows.length,
          current_page: data.currentPage, total_pages: data.totalPages,
          pager_present: data.hasPager, next_present: Boolean(data.nextHref || data.nextDom),
          element_pager: data.structure.element_pager || null,
          next_disabled: data.nextDisabled, scan_limited: Boolean(data.structure.scan_limited) } };
      const deadline = Date.now() + 150000;
      const batch = await readNoticeBatch({ entries, category, limit: body.limit,
        stopped: () => currentBudget.cancelled || currentBudget.exceeded || Date.now() > deadline,
        read: async row => {
          if (!pageFrameBound({ page: opened.page, frame: opened.frame }))
            throw Object.assign(new Error('stale'), { code: 'entry_locator_stale_or_ambiguous' });
          const id = crypto.createHash('sha256').update(`${PORTAL_HOST}\nscript\n${category}\n${row.rowText}`).digest('hex').slice(0, 32);
          scriptNoticeEntries.set(id, { binding: { page: opened.page, frame: opened.frame },
            descriptor: row.descriptor, listUrl: opened.frame.url() });
          noticeMetadata.set(id, { title: row.title, category,
            list_published_at: parseDate(row.descriptor.dateText) });
          await opened.page.waitForTimeout(300);
          return readNotice(id);
        } });
      return { ...batch, entry_method: opened.entry_method || 'reuse_list' };
    });
  }
  if (action === 'cancel') {
    if (currentBudget) currentBudget.cancelled = true;
    return { cancelling: Boolean(currentBudget) };
  }
  if (action === 'capture') {
    const options = {
      pageLimit: Math.max(1, Math.min(200, Number(body.pageLimit || 20))),
      itemLimit: Math.max(1, Math.min(1000, Number(body.itemLimit || 200))),
      requestLimit: Math.max(1, Math.min(10000, Number(body.requestLimit || 400))),
      delayMs: Math.max(250, Math.min(10000, Number(body.delayMs || 1000))),
      dateFrom: /^20\d{2}-\d{2}-\d{2}$/.test(String(body.dateFrom || '')) ? String(body.dateFrom) : null,
      listDateFrom: /^20\d{2}-\d{2}-\d{2}$/.test(String(body.listDateFrom || '')) ? String(body.listDateFrom) : null,
      dateTo: /^20\d{2}-\d{2}-\d{2}$/.test(String(body.dateTo || '')) ? String(body.dateTo) : null,
      keyword: typeof body.keyword === 'string' ? body.keyword.slice(0, 80) : null,
      publicationOrder: body.publicationOrder === 'desc' ? 'desc' : null,
      retryOnly: body.retryOnly === true,
      skipTitleHashes:Array.isArray(body.skipTitleHashes)?[...new Set(body.skipTitleHashes
        .filter(value=>typeof value==='string'&&/^[a-f0-9]{64}$/.test(value)))].slice(0,10000):[],
      resumeCursor: body.resumeCursor && typeof body.resumeCursor === 'object' ? {
        url: String(body.resumeCursor.url || ''),
        offset: Number.isInteger(body.resumeCursor.offset) ? body.resumeCursor.offset : 0,
        ...(typeof body.resumeCursor.entry_title_sha256 === 'string'
          && /^[a-f0-9]{64}$/.test(body.resumeCursor.entry_title_sha256)
          ? {entry_title_sha256:body.resumeCursor.entry_title_sha256}:{}),
        ...(body.resumeCursor.page_number !== undefined ? { page_number:
          Number.isInteger(body.resumeCursor.page_number) ? body.resumeCursor.page_number : -1 } : {})
      } : null
    };
    const selected = Array.isArray(body.categories)
      ? [...new Set(body.categories.map(canonicalCategory).filter(x => categories.includes(x)))] : categories;
    if (!selected.length) return { error: 'category_not_found' };
    return withBudget({ requestLimit: options.requestLimit, delayMs: options.delayMs, trimAssets: true, deadlineAt: body.deadlineAt }, async () => {
      const categoriesSeen = [], listed = [];
      for (const category of selected) {
        if (currentBudget.exceeded || currentBudget.cancelled) break;
        const result = await listCategory(category, options);
        categoriesSeen.push({ category: result.category, pages: result.pages, total_pages: result.total_pages,
          item_count: result.items.length, unknown_dates: result.unknown_dates, unverified_links: result.unverified_links,
          complete: result.complete, reason: result.reason, stage: result.stage || null,
          diagnostics: result.diagnostics || null,
          range_boundary: result.range_boundary || null,
          deferred_entries:result.deferred_entries||0, enumeration_reason:result.reason||null,
          next_cursor: result.next_cursor || null });
        listed.push(...result.items);
        if (['login_required', 'portal_access_not_confirmed', 'destination_scope_denied',
          'destination_unverified', 'destination_address_unsafe', 'destination_dns_changed',
          'unverified_destination_blocked', 'portal_http_rejected', 'navigation_failed',
          'navigation_timeout', 'portal_url_invalid', 'request_limit', 'cancelled',
          'browser_closed', 'browser_disconnected', 'page_frame_binding_lost',
          'proxy_authentication_failed', 'proxy_connection_failed', 'proxy_tunnel_failed',
          'tls_certificate_invalid', 'destination_connect_failed', 'dns_resolution_failed']
          .includes(result.reason)) break;
      }
      const unique = new Map(listed.map(row => [row.id, row]));
      const failures = [], notices = [], readResumeCursors = new Map(), failedReadCursors = new Map();
      const retainUnread = (item, pending = false, reason = 'read_failed') => {
        const cursor = resumeCursorForUnreadItem(noticeListCursors.get(item.id));
        if (!cursor) return;
        if (pending) {
          if (!readResumeCursors.has(item.category)) readResumeCursors.set(item.category, cursor);
        } else {
          const saved = failedReadCursors.get(item.category) || [];
          saved.push({...cursor,entry_id:item.id,reason}); failedReadCursors.set(item.category, saved);
        }
      };
      for (const item of unique.values()) {
        if (currentBudget.exceeded || currentBudget.cancelled) {
          failures.push({ id: item.id, reason: currentBudget.cancelled ? 'cancelled' : 'request_limit' });
          retainUnread(item, true);
          break;
        }
        try {
          if (currentBudget.delayMs) await new Promise(resolve => setTimeout(resolve, currentBudget.delayMs));
          const notice = await readNotice(item.id);
          const scopeDate = notice.latest_published_at || notice.first_published_at || notice.list_published_at;
          notice.in_scope = !options.dateFrom || Boolean(scopeDate && scopeDate >= options.dateFrom && scopeDate <= options.dateTo);
          notice.overlap_verification = !notice.in_scope && Boolean(options.listDateFrom && scopeDate
            && scopeDate >= options.listDateFrom && scopeDate <= options.dateTo);
          if (options.dateFrom && !scopeDate) {
            failures.push({ id: item.id, reason: 'publication_date_unrecognized' });
            retainUnread(item);
          }
          const attachmentLinks = (Array.isArray(notice.attachments) ? notice.attachments.length : 0)
            + (notice.inline_images_not_read || 0) + (notice.rejected_attachments || 0);
          if (!notice.in_scope) {
            notice.attachment_links_count = attachmentLinks;
            notice.attachment_read_count = 0;
            notice.attachments = [];
            notices.push(notice); continue;
          }
          const attachments = [];
          notice.attachment_failure_links = [];
          if (notice.inline_images_not_read) failures.push({id:item.id,reason:'attachment_inline_images_not_read'});
          if (notice.rejected_attachments) failures.push({ id: item.id, reason: 'attachment_destination_blocked' });
          for (const [attachmentIndex, attachmentUrl] of (notice.attachments || []).entries()) {
            if (currentBudget.pdfCount >= 10 || currentBudget.pdfBytes >= 16 * 1024 * 1024) {
              for (const [remainingIndex, remainingUrl] of (notice.attachments || []).entries()) {
                if (remainingIndex >= attachmentIndex) notice.attachment_failure_links.push({url:remainingUrl,index:remainingIndex,reason:'attachment_limit'});
              }
              failures.push({ id: item.id, reason: 'attachment_limit' }); break;
            }
            try { attachments.push({...await downloadPdfWithinBudget(attachmentUrl),source_index:attachmentIndex}); }
            catch (error) { notice.attachment_failure_links.push({url:attachmentUrl,index:attachmentIndex,reason:'attachment_read_failed'});
              failures.push({ id: item.id, reason: 'attachment_read_failed',
              cause:/^[a-z_]{3,80}$/.test(error.code||'')?error.code:'attachment_error' }); }
          }
          notice.attachments = attachments;
          notice.attachment_links_count = attachmentLinks;
          notice.attachment_read_count = attachments.length;
          if(attachmentLinks>attachments.length) {
            try {appendFileSync(path.join(PRIVATE_DIR,'attachment-omissions-sanitized.jsonl'),JSON.stringify({
              at:new Date().toISOString(),category:item.category,id:item.id,
              linked_or_inline_count:attachmentLinks,read_count:attachments.length,
              rejected_count:notice.rejected_attachments||0,
              inline_images_not_read:notice.inline_images_not_read||0,
              stage:'attachment_read',code:'attachment_content_not_read'})+'\n',{encoding:'utf8',mode:0o600});}catch{}
          }
          notices.push(notice);
        }
        catch (error) {
          const titleHash=crypto.createHash('sha256').update(item.title).digest('hex');
          const denied=(error.diagnostics?.navigation_evidence||[]).filter(row=>row.owner_matched
            && row.failure_code==='unverified_destination_blocked' && row.route_decision?.decision==='deny'
            && row.route_decision.destination_sha256===row.url_sha256
            && /^[a-f0-9]{64}$/.test(row.route_decision.policy_sha256||''));
          const restriction=denied.length===1?{...denied[0].route_decision,entry_title_sha256:titleHash}:null;
          failures.push({ id: item.id, title:item.title, reason: restriction?.reason || error.code || 'read_failed',
            ...(restriction?{restriction_evidence:restriction}:{}) });
          if (error.diagnostics) {
            const evidence = error.diagnostics.detail_evidence || {};
            try { appendFileSync(path.join(PRIVATE_DIR,'body-failures-sanitized.jsonl'), JSON.stringify({
              at:new Date().toISOString(),category:item.category,id:item.id,stage:'detail_parse',
              code:['notice_detail_unrecognized','navigation_failed','unverified_destination_blocked',
                'destination_connect_failed','proxy_connection_failed','proxy_tunnel_failed',
                'proxy_authentication_failed','tls_certificate_invalid','navigation_timeout',
                'dns_resolution_failed'].includes(error.code)?error.code:'detail_read_failed',
              browser_error_page:error.diagnostics.browser_error_page===true,
              browser_error_code:/^ERR_[A-Z_]{3,80}$/.test(error.diagnostics.browser_error_code||'')
                ?error.diagnostics.browser_error_code:null,
              matching_titles:Number(evidence.matching_titles)||0,
              substantive_characters:Number(evidence.substantive_characters)||0,
              image_count:Number(evidence.image_count)||0,pdf_link_count:Number(evidence.pdf_link_count)||0,
              visible_element_count:Number(evidence.visible_element_count)||0,
              metadata_label_count:Number(evidence.metadata_label_count)||0,
              ancestor_count:Number(evidence.ancestor_count)||0,
              frame_count:Number(evidence.frame_count)||0,
              document_image_count:Number(evidence.document_image_count)||0
              ,prose_leaf_count:Number(evidence.prose_leaf_count)||0,
              date_leaf_count:Number(evidence.date_leaf_count)||0,
              semantic_article_count:Number(evidence.semantic_article_count)||0,
              title_ancestors:evidence.title_ancestors||[]
              ,popup_states:error.diagnostics.popup_states||[]
              ,entry_title_sha256:crypto.createHash('sha256').update(item.title).digest('hex')
              ,navigation_evidence:error.diagnostics.navigation_evidence||[]
              ,normal_click_performed:error.diagnostics.normal_click_performed===true,
              navigation_failed:error.diagnostics.navigation_failed===true,
              popup_count:Number(error.diagnostics.popup_count)||0,
              inspected_frames:Number(error.diagnostics.inspected_frames)||0,
              frame_reasons:Object.fromEntries(['notice_structure_unrecognized','detail_title_mismatch',
                'detail_scan_limited','login_required','valid'].map(key=>[key,
                  Number(error.diagnostics.frame_reasons?.[key])||0]))
            })+'\n',{encoding:'utf8',mode:0o600}); } catch {}
          }
          retainUnread(item, currentBudget.exceeded || currentBudget.cancelled, error.code||'read_failed');
        }
      }
      for (const result of categoriesSeen) {
        result.failed_cursors = failedReadCursors.get(result.category) || [];
        result.list_next_cursor = result.next_cursor;
        result.list_complete = result.complete;
      }
      for (const [category, cursor] of readResumeCursors) {
        const result = categoriesSeen.find(row => row.category === category);
        if (!result) continue;
        result.next_cursor = resumeCursorForUnreadItem(cursor, result.next_cursor);
        result.complete = false;
        result.reason = currentBudget.cancelled ? 'cancelled' : currentBudget.exceeded ? 'request_limit' : 'notice_read_failed';
        result.stage = 'list_parse';
      }
      for (const item of unique.values()) noticeListCursors.delete(item.id);
      const pagesComplete = categoriesSeen.length === selected.length && categoriesSeen.every(x => x.complete);
      const coverageComplete = captureComplete({ selectedCategories: selected, categoryResults: categoriesSeen,
        listedCount: unique.size, readCount: notices.length, failures: failures.length,
        requestLimitHit: currentBudget.requestLimitHit || currentBudget.exceeded,
        cancelled: currentBudget.cancelled });
      return { categories: categoriesSeen, listed_count: unique.size, notices, failures,
        pending_destinations: [...pendingDestinations.values()],
        complete: pagesComplete && coverageComplete };
    });
  }
  if (action === 'enumerate') {
    const options = {
      pageLimit: Math.max(1, Math.min(200, Number(body.pageLimit || 20))),
      itemLimit: Math.max(1, Math.min(1000, Number(body.itemLimit || 200))),
      requestLimit: Math.max(1, Math.min(10000, Number(body.requestLimit || 400))),
      dateFrom: body.dateFrom ? String(body.dateFrom) : null,
      dateTo: body.dateTo ? String(body.dateTo) : null,
      keyword: typeof body.keyword === 'string' ? body.keyword.slice(0, 40) : null
    };
    const selected = Array.isArray(body.categories)
      ? [...new Set(body.categories.map(canonicalCategory).filter(x => categories.includes(x)))] : categories;
    return withBudget({ requestLimit: options.requestLimit }, async () => {
      await categoryDiscovery();
      const all = [];
      const results = [];
      for (const category of selected) {
        if (currentBudget.exceeded) break;
        const result = await listCategory(category, options);
        results.push({ category: result.category, pages: result.pages, total_pages: result.total_pages,
          item_count: result.items.length, complete: result.complete, reason: result.reason });
        all.push(...result.items);
      }
      const unique = new Map(all.map(row => [row.id, row]));
      return { categories: results, items: [...unique.values()], complete: results.length === selected.length && results.every(x => x.complete) };
    });
  }
  if (action === 'read') {
    const ids = Array.isArray(body.ids) ? body.ids.slice(0, 100).filter(x => typeof x === 'string' && /^[a-f0-9]{32}$/.test(x)) : [];
    return withBudget({ requestLimit: body.requestLimit }, async () => {
      const notices = [];
      const failures = [];
      for (const id of ids) {
        if (currentBudget.exceeded) { failures.push({ id, reason: 'request_limit' }); break; }
        try { notices.push(await readNotice(id)); }
        catch (error) { failures.push({ id, reason: error.code || 'read_failed' }); }
      }
      return { notices, failures, complete: failures.length === 0 && notices.length === ids.length };
    });
  }
  if (action === 'open') {
    const id = String(body.id || '');
    const selected = noticeLinks.get(id) || body.url;
    const safe = selected && safeUrl(selected);
    if (!safe || (id && !noticeMetadata.has(id))) return { opened: false, reason: 'notice_not_in_current_results' };
    const destination = await destinationForUrl(safe);
    if (!destination.approved) return { opened: false, reason: destination.reason || 'destination_unverified' };
    const p = await ensurePage();
    try { await p.goto(safe.u.href, { waitUntil: 'domcontentloaded', timeout: 25000 }); }
    catch (error) { return { opened: false, reason: navigationFailure(error, safe.u.href).code }; }
    const login = await authenticatedPortalCheck(p);
    if (!login.connected) return { opened: false, reason: login.reason || 'login_required' };
    return { opened: true };
  }
  if (action === 'downloadPdf') {
    const safe = safeUrl(String(body.url || ''));
    if (!safe || !/\.pdf(?:$|[?#])/i.test(safe.u.href)) return { error: 'portal_url_unverified_host' };
    const destination = await destinationForUrl(safe);
    if (!destination.approved) return { error: destination.reason || 'destination_unverified' };
    return withBudget({ requestLimit: Math.max(1, Math.min(10000, Number(body.requestLimit || 400))) }, async () => {
      const p = await ensurePage();
      let response;
      try { response = await p.goto(safe.u.href, { waitUntil: 'domcontentloaded', timeout: 30000 }); }
      catch (error) { throw Object.assign(new Error('unavailable'), { code: navigationFailure(error, safe.u.href).code }); }
      if (!response || response.status() < 200 || response.status() >= 300) throw Object.assign(new Error('unavailable'), { code: 'portal_unavailable' });
      return downloadResponse(response, safe.u.href);
    });
  }
  if (action === 'shutdown') {
    if (context) await context.close().catch(() => {});
    context = null; page = null; browserStatus = 'disconnected';
    setTimeout(() => { api.close(); proxy.close(); process.exit(0); }, 200);
    return { stopped: true };
  }
  return { error: 'not_found' };
}

async function downloadPdfWithinBudget(url) {
  const safe = safeUrl(url);
  const destination = safe ? await destinationForUrl(safe) : { approved: false };
  if (!safe || !destination.approved || !/\.pdf(?:$|[?#])/i.test(safe.u.href))
    throw Object.assign(new Error('unavailable'), { code: 'unverified_destination_blocked' });
  const p = await ensurePage();
  if (currentBudget?.delayMs) await new Promise(resolve => setTimeout(resolve, currentBudget.delayMs));
  let response;
  try { response = await p.goto(safe.u.href, { waitUntil: 'domcontentloaded', timeout: 30000 }); }
  catch (error) { throw Object.assign(new Error('unavailable'), { code: navigationFailure(error, safe.u.href).code }); }
  if (!response || response.status() < 200 || response.status() >= 300)
    throw Object.assign(new Error('unavailable'), { code: 'portal_unavailable' });
  return downloadResponse(response, safe.u.href);
}

async function downloadResponse(response, requestedUrl) {
  const header = Number(response.headers()['content-length'] || 0);
  if (header > 5 * 1024 * 1024 || (currentBudget && currentBudget.pdfBytes + header > 16 * 1024 * 1024))
    throw Object.assign(new Error('unavailable'), { code: 'attachment_limit' });
  const final = safeUrl(response.url() || requestedUrl);
  const destination = final ? await destinationForUrl(final) : { approved: false };
  if (!final || !destination.approved)
    throw Object.assign(new Error('unavailable'), { code: 'unverified_destination_blocked' });
  const bytes = await response.body();
  if (bytes.length > 5 * 1024 * 1024 || bytes.length < 5 || bytes.subarray(0, 4).toString('ascii') !== '%PDF')
    throw Object.assign(new Error('unavailable'), { code: 'notice_structure_unrecognized' });
  if (currentBudget) { currentBudget.pdfBytes += bytes.length; currentBudget.pdfCount += 1; }
  return { url: final.u.href, source_url: String(url), filename: path.basename(final.u.pathname).slice(0, 180) || 'portal.pdf',
    bytes: bytes.toString('base64'), size: bytes.length };
}

function sameToken(value) {
  if (!TOKEN || typeof value !== 'string') return false;
  const a = Buffer.from(value), b = Buffer.from(TOKEN);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

const api = http.createServer(async (req, res) => {
  const remote = req.socket.remoteAddress;
  if (remote !== '127.0.0.1' && remote !== '::1' && remote !== '::ffff:127.0.0.1') { res.writeHead(403).end(); return; }
  if (!sameToken(req.headers['x-p33-token'])) { res.writeHead(403).end(); return; }
  let body = Buffer.alloc(0);
  try {
    for await (const part of req) {
      body = Buffer.concat([body, part]);
      if (body.length > BODY_LIMIT) { res.writeHead(413).end(); return; }
    }
    const parsed = body.length ? JSON.parse(body.toString('utf8')) : {};
    const action = new URL(req.url, 'http://127.0.0.1').pathname.replace(/^\/v1\//, '');
    const result = await dispatch(action, parsed);
    const bytes = Buffer.from(JSON.stringify(result));
    res.writeHead(result.error === 'not_found' ? 404 : 200, {
      'Content-Type': 'application/json; charset=utf-8', 'Content-Length': bytes.length,
      'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'
    }).end(bytes);
  } catch (error) {
    // Record code locations only. Never emit request URLs, page text, cookies,
    // or Playwright's error message (which can contain private locators).
    if (!error?.code) recordFatal(error, 'api_operation');
    const code = ['asset_redirect_limit','asset_length_unknown','asset_size_limit','asset_download_is_html',
      'entry_locator_stale_or_ambiguous','entry_target_not_found','notice_detail_identity_unconfirmed',
      'notice_detail_ambiguous','notice_detail_unrecognized','detail_scan_limited','detail_title_mismatch',
      'login_required','portal_unavailable','portal_access_not_confirmed','portal_structure_unrecognized',
      'notice_structure_unrecognized','notice_not_in_current_results','collector_busy','unverified_destination_blocked',
      'external_destination_blocked','destination_scope_denied','destination_address_unsafe','destination_dns_changed',
      'destination_unverified','destination_connect_failed','proxy_authentication_failed','proxy_connection_failed',
      'proxy_tunnel_failed','tls_certificate_invalid','dns_resolution_failed','navigation_timeout','navigation_failed','browser_disconnected',
      'browser_process_closed','browser_closed','browser_profile_in_use','browser_process_start_failed',
      'browser_permission_denied','browser_executable_missing','browser_launch_error_unclassified','portal_http_rejected',
      'collector_error','browser_launch_failed','cancelled','request_limit','portal_url_unverified_host'].includes(error?.code)
      ? error.code : 'collector_error';
    const bytes = Buffer.from(JSON.stringify({ error: code }));
    res.writeHead(500, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': bytes.length, 'Cache-Control': 'no-store' }).end(bytes);
  }
});

const proxy = proxyServer();
await fs.mkdir(PRIVATE_DIR, { recursive: true });
await loadOrigins();
await new Promise((resolve, reject) => proxy.listen(PROXY_PORT, '127.0.0.1', resolve).once('error', reject));
await new Promise((resolve, reject) => api.listen(API_PORT, '127.0.0.1', resolve).once('error', reject));
process.on('SIGTERM', async () => { if (context) await context.close().catch(() => {}); api.close(); proxy.close(); process.exit(0); });
process.on('SIGINT', async () => { if (context) await context.close().catch(() => {}); api.close(); proxy.close(); process.exit(0); });
