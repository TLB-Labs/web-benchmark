import http from 'k6/http';
import crypto from 'k6/crypto';
import encoding from 'k6/encoding';
import execution from 'k6/execution';
import { SharedArray } from 'k6/data';
import { ordinal, send, receive, observe } from 'k6/wb';

const plan = JSON.parse(open('/plan/plan.json'));
const fixture = __ENV.WB_FIXTURE === '1';
const bearer = fixture ? {} : JSON.parse(open('/private/block.json')).bearers;
const base = __ENV.WB_BASE_URL;
const filenames = Object.keys(plan.files).filter(name => name.startsWith('uploads/'));
const uploads = Object.fromEntries(filenames.map(name => {
    // SharedArray cannot retain ArrayBuffers. Only upload iterations open
    // and decode a shared base64 string.
    const payload = new SharedArray(name, () => [encoding.b64encode(open('/plan/' + name, 'b'))]);
    return [name.split('/')[1].split('.')[0], { payload, media: plan.files[name].mediaType, extension: name.split('.').pop() }];
}));
const streams = Object.fromEntries(plan.phases.map(phase => [
    phase.id,
    new SharedArray(phase.id, () => open('/plan/' + phase.plan).trimEnd().split('\n').map(line => JSON.parse(line))),
]));

function vus(rate) {
    if (rate <= 100) return 50;
    if (rate <= 500) return 250;
    if (rate <= 2000) return 1000;
    return 5000;
}

let elapsed = 0;
const scenarios = {};
for (const phase of plan.phases) {
    scenarios[phase.id] = {
        executor: 'constant-arrival-rate', startTime: elapsed + 's',
        rate: Math.round(Number(phase.rate) * 10), timeUnit: '10s',
        duration: phase.seconds + 's', gracefulStop: '5500ms',
        preAllocatedVUs: vus(Number(phase.rate)), maxVUs: vus(Number(phase.rate)),
    };
    elapsed += phase.seconds;
}
export const options = {
    scenarios, maxRedirects: 0, noCookiesReset: false,
    systemTags: ['scenario', 'status', 'method', 'name', 'error_code'],
};

const problemRoot = 'https://tlb-labs.github.io/web-benchmark/problems/';
const problems = {
    [problemRoot + 'stale_version']: [1, 'Stale version'],
    [problemRoot + 'schedule_overlap']: [2, 'Schedule overlap'],
    [problemRoot + 'budget_exceeded']: [3, 'Budget exceeded'],
};
const extensions = ['txt', 'png', 'pdf', 'csv'];

function matching(value, expected) {
    if (expected !== null && typeof expected === 'object') {
        return value !== null && typeof value === 'object'
            && Object.entries(expected).every(([key, element]) => matching(value[key], element));
    }
    return value === expected;
}

function validId(value) {
    return typeof value === 'string' && /^[1-9][0-9]{0,18}$/.test(value)
        && (value.length < 19 || value <= '9223372036854775807');
}

function credentials(user) {
    const id = user.padStart(8, '0');
    return { email: 'u' + id + '@seed.example.test', password: 'WebBenchmark-fixture-v1-' + id + '!' };
}

function utf8(text) {
    // Multipart framing is deliberately ASCII. JSON byte counts use UTF-8.
    return Uint8Array.from(unescape(encodeURIComponent(text)), byte => byte.charCodeAt(0));
}

function multipart(slot, headers) {
    const upload = slot.upload;
    const marker = upload.marker;
    const filename = 'service-' + marker + '.' + extensions[upload.variant];
    const file = uploads[upload.band + '-' + upload.variant + '-' + (slot.ordinal % 4)];
    const bytes = new Uint8Array(encoding.b64decode(file.payload[0]));
    const boundary = 'wb-' + crypto.sha256(marker, 'hex');
    const prefix = utf8(
        '--' + boundary + '\r\nContent-Disposition: form-data; name="parentType"\r\n\r\n' + upload.parent.type +
        '\r\n--' + boundary + '\r\nContent-Disposition: form-data; name="parentId"\r\n\r\n' + upload.parent.id +
        '\r\n--' + boundary + '\r\nContent-Disposition: form-data; name="file"; filename="' + filename +
        '"\r\nContent-Type: ' + file.media + '\r\n\r\n'
    );
    const suffix = utf8('\r\n--' + boundary + '--\r\n');
    const body = new Uint8Array(prefix.length + bytes.length + suffix.length);
    body.set(prefix, 0);
    body.set(bytes, prefix.length);
    body.set(suffix, prefix.length + bytes.length);
    headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary;
    return body.buffer;
}

function classify(response, slot) {
    const contentType = (response.headers['Content-Type'] || '').split(';')[0];
    if (response.status === 409) {
        if (contentType !== 'application/problem+json') return [0, false, {}];
        const value = response.json();
        const expected = problems[value.type];
        const ok = expected && slot.conflict && slot.conflict.problem === expected[0]
            && value.status === 409 && value.title === expected[1] && typeof value.detail === 'string' && value.detail.length > 0;
        return [expected ? expected[0] : 0, Boolean(ok), {}];
    }
    if (response.status !== slot.status) return [0, false, {}];
    if (slot.download) {
        const file = slot.download;
        const disposition = response.headers['Content-Disposition'] || '';
        return [0, contentType === file.mediaType && disposition.startsWith('attachment;')
            && disposition.includes("filename*=UTF-8''")
            && response.body.byteLength === file.sizeBytes
            && crypto.sha256(response.body, 'hex') === file.sha256, {}];
    }
    if (response.status === 204) return [0, !response.body || response.body.byteLength === 0, {}];
    if (contentType !== 'application/json') return [0, false, {}];
    const value = response.json();
    if (!value || typeof value !== 'object') return [0, false, {}];
    if (slot.fixtureLoginUserId) {
        const expiry = Date.parse(value.expiresAt);
        return [0, value.tokenType === 'Bearer' && /^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/.test(value.accessToken)
            && Math.abs(expiry - Date.now() - 86400000) <= 10000, {}];
    }
    if (slot.page) {
        const { offset, limit } = slot.page;
        const ok = value.offset === offset && value.limit === limit && Number.isSafeInteger(value.total) && value.total >= 0
            && Array.isArray(value.items) && value.items.length === Math.min(limit, Math.max(0, value.total - offset))
            && value.items.every(item => item && validId(item.id))
            && new Set(value.items.map(item => item.id)).size === value.items.length
            && (slot.page.exactTotal === undefined || slot.page.exactTotal === value.total);
        return [0, ok, {}];
    }
    const location = response.headers.Location || '';
    const reportPath = '/organisations/' + slot.organisationId + '/reports/' + value.id;
    const hasId = validId(value.id);
    const writes = slot.effect && !slot.effect.id;
    const ok = (!slot.check || matching(value, slot.check))
        && (!slot.checkFields || slot.checkFields.every(key => Object.hasOwn(value, key)))
        && (!writes || hasId)
        && (slot.operation !== 'createReport' || location === reportPath);
    return [0, ok, value];
}

export default function () {
    const phase = execution.scenario.name;
    const index = ordinal();
    const slot = streams[phase][index];
    const headers = { Accept: slot.download ? slot.download.mediaType : 'application/json', ...slot.headers };
    if (fixture) headers['X-WB-Fixture-Slot'] = String(slot.fixtureResponse);
    if (!slot.fixtureLoginUserId) headers.Authorization = 'Bearer ' + (fixture ? 'A'.repeat(43) : bearer[slot.actor.userId]);
    let body = null;
    if (slot.upload) {
        body = multipart(slot, headers);
    } else if (slot.body || slot.fixtureLoginUserId) {
        body = utf8(JSON.stringify(slot.fixtureLoginUserId ? credentials(slot.fixtureLoginUserId) : slot.body)).buffer;
        headers['Content-Type'] = 'application/json';
    }
    send();
    const response = http.request(slot.method, base + slot.path, body, {
        headers, timeout: '5s', redirects: 0, responseType: 'binary', tags: { name: slot.operation },
    });
    receive();
    let problem = 0, ok = false, value = {};
    try {
        [problem, ok, value] = classify(response, slot);
    } catch (_) {
        // Malformed JSON or incomplete content is an observed incorrect outcome.
    }
    observe(response.status, response.error_code || 0, problem, Number(ok), body ? body.byteLength : 0,
        response.body ? response.body.byteLength : 0, validId(value.id) ? value.id : '0',
        Number.isInteger(value.version) && value.version > 0 ? value.version : 0);
}
