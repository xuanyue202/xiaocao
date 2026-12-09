"""Catalogue-first local acquisition; the native room route stays archived."""
from datetime import datetime, timedelta
import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .enrichment_types import EnrichmentError, EnrichmentDiagnosticError
from .catalogue_source import validate_catalogue_item
from .human_playback import enable_capture_listener_pac
from .recorded_recovery import bind_recorded_recovery, collect_recorded_proof
from .replay_catalog import (
    ReplayCatalogConfig, ReplayCatalogError, catalogue_navigation_peer,
    inspect_original, verify_original,
)

RECORDED_BROWSER_INSTRUCTIONS = (
    '打开course_url课程列表；若已在该列表则沿用当前页面。如既有授权课程的预览提示先加入学习，点击当前页面可见的“加入学习”一次并读回结果。'
    '若进入小鹅通/eLink账号登录页，立即返回account_login_required，让用户本人登录；'
    '登录后返回同一课程列表。按钮或布局变化时检查当前页面并按正常课程导航，'
    '可使用目录“排序→倒序”并向下滚动加载，选择recording.title对应的精确日期录像；核对v_资源和有限时长，捕获实际HTTP后离开播放器。'
    'recording_url只用于校验目标；登录、协议、付款及实际报名决定由用户处理。'
    '不要操作微信或打开直播间，不导出票据。'
)


def recorded_mode(config_path):
    if not config_path.exists():
        return False
    try:
        config=json.loads(config_path.read_text())
        if not isinstance(config,dict):raise ValueError('invalid root')
        value=config.get('replay_catalog',{})
        if not isinstance(value,dict):raise ValueError('invalid catalogue')
    except (OSError,ValueError,TypeError) as exc:
        raise EnrichmentDiagnosticError('native entry configuration unreadable',category='contract_error',
            code='native_entry_configuration_unreadable',stage='native_entry') from exc
    mode=value.get('acquisition_mode','native_human')
    if mode not in {'recorded_course','native_human'}:
        raise EnrichmentError('unknown recorded acquisition mode')
    return mode=='recorded_course'


def _validate_recorded_browser_response(response):
    status=response.get('status')
    common_fields={'action','subscription_id','status'}
    media_fields=('candidate_id','player_duration_seconds','player_left')
    if status=='account_login_required':
        if set(response)!=common_fields:
            raise EnrichmentError('recorded account-login response fields invalid')
        return
    if status!='observed':
        raise EnrichmentError('recorded Browser response status invalid')
    if set(response)!=common_fields|set(media_fields):
        raise EnrichmentError('recorded Browser observation response fields invalid')
    candidate=response.get('candidate_id')
    duration=response.get('player_duration_seconds')
    if (not isinstance(candidate,str) or not candidate.strip()
        or isinstance(duration,bool) or not isinstance(duration,(int,float))
        or not math.isfinite(duration) or duration<=0
        or response.get('player_left') is not True):
        raise EnrichmentError('recorded Browser observation response invalid')


def annotate_inventory(originals,config_path):
    """A configured, explicitly labelled history link is navigation inventory."""
    if not recorded_mode(config_path):return originals
    value=json.loads(config_path.read_text())['replay_catalog']
    config=ReplayCatalogConfig.from_dict(value)
    navigation=value.get('navigation_source_url')
    if not navigation:return originals
    for item in originals:
        peer = catalogue_navigation_peer(config, item, originals)
        if peer is not None:
            peer.update(recorded_inventory_reason='catalogue_navigation',
                        alternate_entry_of=item['identity'])
    return originals


def catalogue_replay_not_before(source):
    # Use the later same-day gate when the catalogue has no verified ending time.
    return datetime.fromisoformat(source['source_event_date']).replace(hour=21, tzinfo=ZoneInfo('Asia/Shanghai'))


def check_recorded_playback(sub,manifest,item,*,reason):
    if item.get('activated') is True or reason=='captured_window_cleanup' or item.get('human_playback_deferred'):
        return item
    root=sub.output_dir.resolve();identity=item['identity'];capture_id=item['capture_job_id']
    try:
        config=ReplayCatalogConfig.from_dict(json.loads(
            (root.parent/'native_share_bridge.json').read_text())['replay_catalog'])
    except (ReplayCatalogError, OSError, ValueError, KeyError, TypeError) as exc:
        safe = exc if isinstance(exc, ReplayCatalogError) else ReplayCatalogError(
            'catalog_configuration_invalid')
        raise _catalogue_diagnostic(safe, identity, capture_id) from exc
    source = validate_catalogue_item(item, identity, config=config)
    now = sub.clock().astimezone(ZoneInfo('Asia/Shanghai'))
    if source is None:
        from .xiaocao_wechat import parse_xiaocao_live_messages, read_original_history
        originals = parse_xiaocao_live_messages(read_original_history(sub.history_reader, item['published_at']))
        try:
            verify_original(item, identity, originals)
        except ReplayCatalogError as exc:
            raise _catalogue_diagnostic(exc, identity, capture_id) from exc
        published = datetime.fromisoformat(item['published_at']).astimezone(now.tzinfo)
        earliest = published.replace(hour=11 if published.hour < 12 else 21, minute=0, second=0, microsecond=0)
        if item.get('announced_start_at'):
            earliest = max(earliest, datetime.fromisoformat(item['announced_start_at']).astimezone(now.tzinfo))
    def wait(code, deadline):
        return sub._transition(manifest, item, 'awaiting_playback', acquisition_mode='recorded_course',
            recorded_catalog_state=code, recorded_next_poll_at=deadline.isoformat())
    if source is not None:
        earliest = catalogue_replay_not_before(source)
    if now < earliest:
        return wait('replay_check_not_due', earliest)
    due=item.get('recorded_next_poll_at')
    if due and now<datetime.fromisoformat(due):
        return item
    service=sub.capture_driver._service(identity)
    current=service.capture_store.latest(capture_id) or {}
    binding=current.get('recorded_replay_binding')
    if binding:
        bind_recorded_recovery(root,identity,capture_id,Path(binding['proof_path']),driver=sub.capture_driver)
        manifest.update(sub._load())
        return manifest['items'][identity]
    # A bound effect cannot be replaced by a catalogue result.
    sub.capture_driver.require_idle_human_entry(identity,capture_id)
    if source:
        recording = {key: source[key] for key in ('resource_id', 'title', 'duration_seconds', 'course_id')}
    else:
        try:
            result = inspect_original(config, item, originals=originals, now=now, allow_multipart=True)
        except ReplayCatalogError as exc:
            raise _catalogue_diagnostic(exc, identity, capture_id) from exc
        recordings = result.get('recordings')
        if recordings:
            # Preserve each observed part; assembly has its own completeness gate.
            return _observe_recording_parts(sub, manifest, item, config, recordings, now)
        recording = result.get('recording')
        if recording:
            owners = [
                row for row in manifest['items'].values()
                if (row.get('catalogue_source') or {}).get('resource_id') == recording['resource_id']
                and row.get('status') != 'superseded'
            ]
            if len(owners) > 1:
                raise _catalogue_diagnostic(ReplayCatalogError('catalogue_resource_ownership_ambiguous'), identity, capture_id)
            if owners:
                owner = owners[0]
                if owner.get('status') == 'completed' and owner.get('mailbox_content_sha256'):
                    return sub._transition(manifest, item, 'superseded',
                        alternate_entry_of=owner['identity'], recorded_inventory_reason='catalogue_owns_resource')
                if owner.get('status') != 'discovered' or owner.get('capture_job_id'):
                    return wait('catalogue_resource_already_owned', now + timedelta(minutes=5))
                sub._transition(manifest, owner, 'superseded', alternate_entry_of=identity,
                    recorded_inventory_reason='original_owns_catalogue_resource')
    if not recording:
        return wait('recording_not_published',now+timedelta(seconds=300))
    proof_path = _observe_recording(sub,item,config,recording,now)
    bind_recorded_recovery(root,identity,capture_id,proof_path,driver=sub.capture_driver)
    manifest.update(sub._load())
    return manifest['items'][identity]


def _observe_recording(sub,item,config,recording,now,*,recording_parts=None):
    root=sub.output_dir.resolve();identity=item['identity'];capture_id=item['capture_job_id']
    sub.capture_driver.prepare_human_playback(identity,capture_id)
    enable_capture_listener_pac()
    folder=root/'items'/identity
    suffix = '-'+recording['resource_id'] if recording_parts else ''
    claim_path=folder/f'recorded-observation-{sub.human_entry_session_id}{suffix}.json'
    if claim_path.exists():
        claim=json.loads(claim_path.read_text())
        if (claim.get('identity')!=identity or claim.get('capture_job_id')!=capture_id
            or claim.get('resource_id')!=recording['resource_id']
            or claim.get('recording_parts')!=recording_parts):
            raise EnrichmentError('recorded observation changed original')
    else:
        claim=dict(identity=identity,capture_job_id=capture_id,resource_id=recording['resource_id'],
            observed_after=now.isoformat())
        if recording_parts:
            claim['recording_parts']=recording_parts
        with claim_path.open('x') as f:json.dump(claim,f);f.write('\n')
    request=dict(event='daily_browser_input_required',adapter='xiaocao_wechat_live',
        action='observe_authorized_recorded_course',subscription_id=identity,capture_job_id=capture_id,
        recording=recording,observation_receipt_path=str(claim_path),
        course_url=config.learning_url,
        recording_entry='catalogue_row',
        recording_url=f"{config.origin}/p/course/video/{recording['resource_id']}?"+urlencode(dict(product_id=config.course_id,course_id=config.course_id)),
        instructions=RECORDED_BROWSER_INSTRUCTIONS,
        required_response=dict(action='observe_authorized_recorded_course',subscription_id=identity,
            one_of=[
                dict(status='observed',candidate_id='non-empty string',
                    player_duration_seconds='positive finite number',player_left=True),
                dict(status='account_login_required'),
            ]))
    response=sub._exchange_browser(request,item)
    sub._validate_browser_response(request,response)
    _validate_recorded_browser_response(response)
    if response.get('status')=='account_login_required':
        error=EnrichmentDiagnosticError(
            'recorded course account login is required',
            category='authentication_error',
            code='recorded_course_account_login_required',
            stage='recorded_course_authorization',
        )
        error.waiting_items=[dict(identity=identity,capture_job_id=capture_id,
            stage='recorded_course_authorization')]
        raise error
    sub.capture_driver.require_idle_human_entry(identity,capture_id)
    proof=collect_recorded_proof(root,identity,capture_id,response['candidate_id'],
        player_duration=response['player_duration_seconds'],player_left=response['player_left'],
        driver=sub.capture_driver,observation_path=claim_path)
    proof_path=claim_path.with_name(claim_path.name.replace('recorded-observation-','recorded-proof-'))
    if proof_path.exists():
        if json.loads(proof_path.read_text())!=proof:
            raise EnrichmentError('recorded retained proof changed')
    else:
        with proof_path.open('x') as f:json.dump(proof,f,ensure_ascii=False,indent=2);f.write('\n')
    return proof_path


def _observe_recording_parts(sub,manifest,item,config,recordings,now):
    """Retain all independent resources under the original course capture."""
    root=sub.output_dir.resolve();identity=item['identity'];capture_id=item['capture_job_id']
    service=sub.capture_driver._service(identity)
    current=service.capture_store.latest(capture_id)
    parts=current.get('recorded_parts') or dict(recordings=recordings,proofs=[])
    if parts['recordings']!=recordings:
        raise EnrichmentError('recorded course part catalogue changed')
    for recording in recordings[len(parts['proofs']):]:
        path=_observe_recording(sub,item,config,recording,sub.clock(),recording_parts=recordings)
        parts['proofs'].append(dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        current=service.capture_store.transition(current,'recorded_part_observed',recorded_parts=parts)
    from .recorded_parts import _proofs
    _proofs(current,item)
    bind_recorded_recovery(root,identity,capture_id,Path(parts['proofs'][0]['path']),
                           driver=sub.capture_driver)
    manifest.update(sub._load())
    return manifest['items'][identity]


def _catalogue_diagnostic(error, identity, capture_id):
    diagnostic = EnrichmentDiagnosticError(
        'recorded catalogue needs source verification',
        category='provider_contract_error', code=str(error), stage='recorded_catalog',
    )
    diagnostic.waiting_items = [dict(identity=identity, capture_job_id=capture_id,
                                    stage='recorded_catalog')]
    return diagnostic


def check_catalogue_session(sub, config):
    """Inspect the actual logged-in course surface before acquiring a listener."""
    request = {
        'event': 'daily_browser_input_required',
        'adapter': 'xiaocao_wechat_live',
        'action': 'inspect_recorded_course_session',
        'subscription_id': 'catalogue:' + config.course_id,
        'course_url': config.learning_url,
        'instructions': (
            '用 OpenCLI 的 xiaocao-recorded-course 会话和现有 Edge profile 打开 course_url。'
            '确认当前是对应课程的已登录列表。仅在预览提示需要加入学习时点击一次现有入口；'
            '如果进入真实的小鹅通登录页，在网页选择微信登录并保留二维码，请用户本人扫码。'
            '扫码后自行返回同一课程列表，看到列表才回复 course_list_ready。'
            '如果当轮不能完成扫码，返回 account_login_required 保留入口，下次继续。'
            '不要开启播放器、操作微信客户端或返回凭据。'
        ),
        'response_statuses': ['course_list_ready', 'account_login_required'],
    }
    response = sub.browser_exchange(request)
    sub._validate_browser_response(request, response)
    if set(response) != {'action', 'subscription_id', 'status'}:
        raise EnrichmentError('recorded session response fields invalid')
    if response['status'] == 'account_login_required':
        raise EnrichmentDiagnosticError(
            'recorded course account login is required',
            category='authentication_error', code='recorded_course_account_login_required',
            stage='recorded_course_authorization',
        )
    if response['status'] != 'course_list_ready':
        raise EnrichmentError('recorded session response status invalid')


def catalogue_queue_blockers(sub, manifest, *, except_identity):
    """Do not arm a second capture while a previous local effect is unresolved."""
    from .catalogue_source import latest_shared_captures

    shared = latest_shared_captures(sub.output_dir.parent.parent / 'kol_capture_jobs.jsonl', require_existing=True)
    unresolved_download = {'download_claimed', 'download_retry_claimed', 'downloading', 'download_failed'}
    blockers = [row['job_id'] for row in shared if row.get('status') in unresolved_download]
    for item in manifest['items'].values():
        if item['identity'] == except_identity:
            continue
        job = item.get('capture_job_id')
        if not job:
            continue
        service = sub.capture_driver._service(item['identity'])
        capture = service.capture_store.latest(job)
        if capture is None:
            blockers.append(job)
            continue
        if capture.get('status') in unresolved_download:
            blockers.append(job)
        elif capture.get('status') == 'downloaded' and item.get('status') != 'completed':
            # The completed local download no longer owns the shared listener
            # once its exact capture cleanup has been recorded. Its separate
            # upload/mailbox claim remains on that original identity.
            if service._event('capture_cleanup_completed', capture_job_id=job) is None:
                blockers.append(job)
    return sorted(set(blockers))


def catalogue_discovery_enabled(config_path):
    if not recorded_mode(config_path):
        return False
    return 'catalogue_discovery_since' in json.loads(config_path.read_text())['replay_catalog']


def catalogue_delivery_mode(config_path):
    """Select the local validation boundary before any transfer can be attempted."""
    options = json.loads(config_path.read_text())['replay_catalog']
    value = options.get('catalogue_delivery_mode', 'handoff')
    if value not in {'local_media', 'handoff'}:
        raise ReplayCatalogError('catalogue_delivery_mode_invalid')
    return value


def scan_catalogue(sub, manifest, *, check_session, exact_resource=None):
    """Admit published course discoveries while preserving existing capture claims."""
    from .catalogue_source import (
        CatalogueInventory, CatalogueSourceError, completed_resource_matches,
        latest_shared_captures, shared_capture_matches,
    )
    from datetime import date

    config_path = sub.output_dir.parent / 'native_share_bridge.json'
    if not recorded_mode(config_path):
        return None
    options = json.loads(config_path.read_text())['replay_catalog']
    if exact_resource is None and 'catalogue_discovery_since' not in options:
        return None
    config = ReplayCatalogConfig.from_dict(options)
    try:
        cutoff = date.fromisoformat(exact_resource[1] if exact_resource else options['catalogue_discovery_since'])
    except (TypeError, ValueError) as exc:
        raise ReplayCatalogError('catalog_discovery_cutoff_invalid') from exc
    if check_session:
        check_catalogue_session(sub, config)

    try:
        def probe_detail(row):
            if exact_resource:
                return row['resource_id'] == exact_resource[0]
            today = sub.clock().astimezone(ZoneInfo('Asia/Shanghai')).date()
            month, day = map(int, re.search(r"(\d{1,2})月(\d{1,2})日", row['title']).groups())
            for year in range(cutoff.year, today.year + 1):
                try:
                    if cutoff <= date(year, month, day) <= today:
                        return True
                except ValueError:
                    continue
            return False

        scan = CatalogueInventory(sub.output_dir / 'catalogue_inventory.jsonl', config).observe(
            now=sub.clock, resolve_detail_for=probe_detail if check_session else None,
        )
        shared = latest_shared_captures(sub.output_dir.parent.parent / 'kol_capture_jobs.jsonl', require_existing=True)
    except CatalogueSourceError as exc:
        raise ReplayCatalogError('catalog_discovery_inventory_invalid') from exc

    items = manifest['items']
    known_resources = set()
    completed_resources = set()
    verified_current = {source["identity"]: source for source in scan["verified_current_sources"]}
    legacy_sessions = set()
    for item in items.values():
        source = validate_catalogue_item(item, item['identity'])
        if source:
            known_resources.add(source['resource_id'])
            current = verified_current.get(source["identity"])
            if (item.get("status") == "completed"
                and re.fullmatch(r"[0-9a-f]{64}", str(item.get("handoff_id") or ""))
                and re.fullmatch(r"[0-9a-f]{64}", str(item.get("mailbox_content_sha256") or ""))
                and current is not None and completed_resource_matches(source, current)):
                completed_resources.add(source["resource_id"])
            continue
        bound = item.get('recorded_replay_binding') or {}
        resource_id = (bound.get('recording') or {}).get('resource_id')
        resource_id = resource_id or item.get('source_resource_id')
        if resource_id and resource_id.startswith('v_'):
            known_resources.add(resource_id)
        if item.get('published_at') and item.get('status') not in {
            'historical_baseline', 'unsupported_resource', 'unsupported_application', 'superseded',
        } and not item.get('recorded_inventory_reason'):
            event_time = datetime.fromisoformat(item['published_at']).astimezone(ZoneInfo('Asia/Shanghai'))
            if not bound:
                legacy_sessions.add((event_time.date(), 'preopen' if event_time.hour < 12 else 'review'))

    added = []
    available = []
    held = []
    for candidate in scan['candidates']:
        day = date.fromisoformat(candidate['source_event_date'])
        resource_id = candidate['resource_id']
        if day < cutoff or (exact_resource and (resource_id != exact_resource[0] or day != cutoff)):
            continue
        overlap = next((reason for row in shared if (reason := shared_capture_matches(row, candidate))), None)
        if overlap:
            held.append({'resource_id': resource_id, 'title': candidate['title'], 'reason': overlap})
            continue
        if candidate['identity'] in items:
            available.append(candidate['identity'])
            continue
        if resource_id in known_resources:
            continue
        if (day, candidate['session_hint']) in legacy_sessions:
            held.append({'resource_id': resource_id, 'title': candidate['title'],
                         'reason': 'same_session_original_requires_reconciliation'})
            continue
        source = {key: value for key, value in candidate.items() if key != 'first_qualified_at'}
        source['observed_at'] = candidate['first_qualified_at']
        identity = source['identity']
        items[identity] = {
            'identity': identity, 'catalogue_source': source, 'status': 'discovered',
            'updated_at': sub._now(),
        }
        added.append(identity)
        available.append(identity)
    # Keep undated-year resources visible whenever their literal month/day
    # could fall inside the configured window, even after a long outage.
    today = sub.clock().astimezone(ZoneInfo('Asia/Shanghai')).date()
    def could_be_current(row):
        title = row.get('title') or ''
        dates = re.findall(r"(?<!\d)(\d{1,2})月(\d{1,2})日", title)
        iso_dates = re.findall(r"(?<!\d)(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)", title)
        for year, month, day in iso_dates:
            try:
                if cutoff <= date(int(year), int(month), int(day)) <= today:
                    return True
            except ValueError:
                continue
        if not dates:
            return not iso_dates
        for year in range(cutoff.year, today.year + 1):
            for month, day in dates:
                try:
                    value = date(year, int(month), int(day))
                except ValueError:
                    continue
                if cutoff <= value <= today:
                    return True
        return False

    unresolved = [row for row in scan['unresolved'] if row.get('resource_type') == 3
                  and row.get("resource_id") not in completed_resources
                  and could_be_current(row)]
    sub._save(manifest)
    return {'discovered_identities': added, 'available_identities': available, 'held': held,
            'unresolved': unresolved, 'unresolved_count': len(unresolved)}
