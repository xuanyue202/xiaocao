import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest

from xiaocao.kol.capture import CaptureJobStore
from xiaocao.kol.enrichment_types import EnrichmentError
from xiaocao.kol.recorded_parts import advance_recorded_parts, verify_assembly
from xiaocao.kol.recorded_parts import resume_recorded_part
from xiaocao.kol.xiaocao_live import XiaocaoLiveService


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def parts(tmp_path, monkeypatch):
    monkeypatch.setattr("xiaocao.kol.recorded_parts._require_complete_recording_set", lambda *_: None)
    identity = 'kol-wechat-'+'a'*24
    capture_id = 'kol-original'
    item = dict(identity=identity, capture_job_id=capture_id,
                published_at='2026-11-11T16:59:00+08:00', message_sha256='b'*64)
    recordings = [
        dict(resource_id=f'v_{index:024x}', title=f'11月11日复盘大师班直播片段{index}',
             duration_seconds=60, course_id='course_Example')
        for index in (1, 2)
    ]
    proofs, tasks = [], []
    evidence = tmp_path/'merchant.json'
    evidence.write_text('{}')
    for index, recording in enumerate(recordings, 1):
        media = tmp_path/f'part{index}-compressed.mp4'
        subprocess.run([
            'ffmpeg','-nostdin','-v','error','-f','lavfi','-i',
            f'color=c={"red" if index==1 else "blue"}:s=32x32:r=1:d=60',
            '-c:v','libx264','-pix_fmt','yuv420p',str(media),
        ], check=True)
        proof = dict(
            identity=identity, capture_job_id=capture_id, source_message_sha256='b'*64,
            published_at=item['published_at'], recording=recording,
            recording_parts=recordings, app_id='appTest123', candidate_id=f'candidate{index}',
            media_file_id=str(5001834827453270699+index), media_resource_sha256='c'*64,
            entitled_course=True, player_left=True, method='authorized_recorded_course_web',
            finite_playlist=dict(ended=True, duration_seconds=60,
                                 path=str(evidence), sha256=sha(evidence)),
        )
        for key in ('catalog_evidence','detail_evidence','play_evidence'):
            proof[key] = dict(path=str(evidence), sha256=sha(evidence))
        path = tmp_path/f'proof{index}.json'
        path.write_text(json.dumps(proof))
        proofs.append(dict(path=str(path),sha256=sha(path)))
        tasks.append(dict(id=f'task{index}', status='done', name=media.name,
            meta=dict(opts=dict(path=str(tmp_path),name=media.name), labels=dict(
                capture_id=proof['candidate_id'], recorded_resource_id=recording['resource_id'],
                recorded_media_file_id=proof['media_file_id'], type='live_capture',
                compress='true', compress_inline='true', hls_duration_sec='60'))))
    store = CaptureJobStore(tmp_path/'capture.jsonl')
    capture = store._append(dict(job_id=capture_id, status='captured',
        source_subscription_id=identity, source_message_sha256='b'*64,
        source_published_at=item['published_at'],
        recorded_parts=dict(recordings=recordings, proofs=proofs,
            downloads=[dict(claimed=True, task_id='task1'), dict(claimed=True, task_id='task2')])))
    calls = []
    root = tmp_path/'live'/'kol_xiaocao_live'/'wechat_subscription'
    output = root/'items'/identity
    output.mkdir(parents=True)
    (root/'manifest.json').write_text(json.dumps({'items': {identity: item}}))
    (root.parent.parent/'kol_capture_jobs.jsonl').touch()
    service = SimpleNamespace(
        output_dir=output, capture_store=store, _runner=subprocess.run,
        sniffer=SimpleNamespace(
            complete_tasks_for_reconciliation=lambda: tasks,
            start_download=lambda _:calls.append('unexpected download'),
        ),
    )
    return service,item,tasks,calls,capture


def test_recorded_parts_assemble_whole_video_and_reuse_exact_provider_tasks(parts):
    service,item,_,calls,_=parts
    result=advance_recorded_parts(service,item)
    assert result['job_id']==item['capture_job_id']
    assert result['status']=='downloaded'
    assembly=verify_assembly(result,item)
    assert assembly['duration_seconds']==120
    assert [part['task']['id'] for part in assembly['parts']]==['task1','task2']
    assert calls==[]
    again=advance_recorded_parts(service,item)
    assert again['recorded_parts']['assembly']==assembly
    assert calls==[]
    changed={**result,'media_path':str(service.output_dir/'wrong.mp4')}
    with pytest.raises(EnrichmentError,match='artifact changed'):
        verify_assembly(changed,item)
    media=Path(assembly['path'])
    media.write_bytes(b'changed')
    with pytest.raises(EnrichmentError,match='artifact changed'):
        verify_assembly(result,item)


def test_partial_observation_remains_idle_for_missing_proofs(parts):
    service,item,_,calls,capture=parts
    state=capture['recorded_parts']
    state['proofs']=state['proofs'][:1]
    partial=service.capture_store.transition(capture,'recorded_part_observed',
        status='awaiting_capture',recorded_parts=state)
    assert XiaocaoLiveService.advance_capture(service,item['capture_job_id']) == partial
    assert calls == []


def test_recorded_parts_missing_or_ambiguous_provider_task_never_resubmits(parts):
    service,item,tasks,calls,capture=parts
    state=capture['recorded_parts']
    state['downloads']=[dict(claimed=True),{}]
    service.capture_store.transition(capture,'claim_retained',recorded_parts=state)
    tasks.clear()
    with pytest.raises(EnrichmentError,match='dispatch requires'):
        advance_recorded_parts(service,item)
    assert calls==[]


def test_recorded_parts_preserve_parent_and_wait_for_all_parts(parts):
    service,item,tasks,calls,_=parts
    tasks[1]['status']='running'
    result=advance_recorded_parts(service,item)
    assert result['status']=='downloading'
    assert result['download_task_id']=='task2'
    assert result['recorded_parts']['downloads'][0]['receipt']['task']['id']=='task1'
    assert not result.get('media_path')
    assert not result['recorded_parts'].get('assembly')
    assert calls==[]
    tasks[1]['status']='done'
    final=advance_recorded_parts(service,item)
    assert final['status']=='downloaded'
    assert final['job_id']==item['capture_job_id']


def test_recorded_parts_resume_hash_bound_assembly_move(parts,monkeypatch):
    service,item,_,calls,_=parts
    import xiaocao.kol.recorded_parts as module
    real_replace=module.os.replace
    monkeypatch.setattr(module.os,'replace',lambda *_:(_ for _ in ()).throw(OSError('interrupted')))
    with pytest.raises(OSError):
        advance_recorded_parts(service,item)
    retained=service.capture_store.latest(item['capture_job_id'])
    assert retained['event']=='recorded_assembly_claimed'
    monkeypatch.setattr(module.os,'replace',real_replace)
    final=advance_recorded_parts(service,item)
    assert final['status']=='downloaded'
    assert verify_assembly(final,item)['duration_seconds']==120
    assert calls==[]


def test_recorded_parts_reject_changed_proof_and_wrong_resource(parts):
    service,item,tasks,calls,capture=parts
    tasks[0]['meta']['labels']['recorded_resource_id']='v_'+'f'*24
    state=capture['recorded_parts']
    state['downloads']=[dict(task_id='task1',claimed=True),{}]
    service.capture_store.transition(capture,'claim_retained',recorded_parts=state)
    with pytest.raises(EnrichmentError,match='provider task binding'):
        advance_recorded_parts(service,item)
    assert calls==[]


def test_recorded_parts_pause_resume_uses_current_part_task(parts):
    service,item,tasks,calls,_=parts
    tasks[1]['status']='running'
    current=advance_recorded_parts(service,item)
    assert current['download_task_id']=='task2'
    current=service.capture_store.transition(current,'user_paused',user_resume_required=True)
    tasks[1]['status']='pause'
    service.sniffer.resume_task=lambda task_id: (
        calls.append(task_id), tasks[1].update(status='running'))
    with pytest.raises(EnrichmentError,match='explicit resume'):
        resume_recorded_part(service,current)
    assert calls==[]
    resumed=resume_recorded_part(service,current,user_resume_authorized=True)
    assert calls==['task2']
    assert resumed['download_task_id']=='task2'
    assert resumed['user_resume_required'] is False
    with pytest.raises(EnrichmentError,match='unconsumed paused'):
        resume_recorded_part(service,resumed,user_resume_authorized=True)
    assert calls==['task2']
    paused=service.capture_store.transition(resumed,'user_paused_again',user_resume_required=True)
    tasks[1]['status']='pause'
    resumed_again=resume_recorded_part(service,paused,user_resume_authorized=True)
    assert calls==['task2','task2']
    assert resumed_again['user_resume_required'] is False


def test_interrupted_resume_is_reconciled_before_next_pause(parts):
    service,item,tasks,calls,_=parts
    tasks[1]['status']='running'
    current=advance_recorded_parts(service,item)
    state=current['recorded_parts']
    state['downloads'][1]['resume_claim']=True
    service.capture_store.transition(current,'interrupted_resume',recorded_parts=state)
    reconciled=advance_recorded_parts(service,item)
    assert 'resume_claim' not in reconciled['recorded_parts']['downloads'][1]
    paused=service.capture_store.transition(reconciled,'user_paused',user_resume_required=True)
    tasks[1]['status']='pause'
    service.sniffer.resume_task=lambda task_id: (calls.append(task_id),tasks[1].update(status='running'))
    resume_recorded_part(service,paused,user_resume_authorized=True)
    assert calls == ['task2']


def test_new_pause_during_resume_readback_is_not_overwritten(parts):
    service,item,tasks,calls,_=parts
    tasks[1]['status']='running'
    current=advance_recorded_parts(service,item)
    paused=service.capture_store.transition(current,'user_paused',user_resume_required=True)
    tasks[1]['status']='pause'
    def read():
        service.capture_store.transition(paused,'new_user_pause',user_resume_required=True)
        return tasks
    service.sniffer.complete_tasks_for_reconciliation=read
    service.sniffer.resume_task=lambda task_id: calls.append(task_id)
    result=resume_recorded_part(service,paused,user_resume_authorized=True)
    assert result['event']=='new_user_pause'
    assert calls==[]


def test_recorded_parts_provider_readback_cannot_overwrite_new_pause(parts):
    service,item,tasks,calls,capture=parts
    def read():
        service.capture_store.transition(capture,'new_user_pause',user_resume_required=True)
        return tasks
    service.sniffer.complete_tasks_for_reconciliation=read
    result=advance_recorded_parts(service,item)
    assert result['user_resume_required'] is True
    assert result['event']=='new_user_pause'
    assert calls==[]
    assert not result['recorded_parts'].get('assembly')


def test_other_task_for_same_recorded_resource_is_not_adopted(parts):
    service, item, tasks, calls, capture = parts
    state = capture["recorded_parts"]
    state["downloads"] = [{}, {}]
    service.capture_store.transition(capture, "waiting", recorded_parts=state)
    with pytest.raises(EnrichmentError, match="conflicts with another provider task"):
        advance_recorded_parts(service, item)
    assert calls == []


def test_different_candidate_with_same_file_conflicts(parts):
    service, item, tasks, calls, capture = parts
    other = json.loads(json.dumps(tasks[0]))
    other["id"] = "other-task"
    other["meta"]["labels"]["capture_id"] = "different-candidate"
    tasks.append(other)
    with pytest.raises(EnrichmentError, match="conflicts with another provider task"):
        advance_recorded_parts(service, item)
    assert calls == []


def test_part_set_without_external_completeness_evidence_stays_pending(parts, monkeypatch):
    from xiaocao.kol import recorded_parts
    from xiaocao.kol.enrichment_types import EnrichmentDiagnosticError

    service, item, _, _, _ = parts
    def hold(*_):
        raise EnrichmentDiagnosticError("complete set unverified", category="provider_contract_error",
                                        code="recorded_parts_completeness_unverified", stage="recorded_catalog")
    monkeypatch.setattr(recorded_parts, "_require_complete_recording_set", hold)
    with pytest.raises(EnrichmentDiagnosticError, match="complete set unverified"):
        advance_recorded_parts(service, item)
    state = service.capture_store.latest(item["capture_job_id"])
    assert len([part for part in state["recorded_parts"]["downloads"] if part.get("receipt")]) == 2
    assert not state["recorded_parts"].get("assembly")


def test_existing_assembly_without_completeness_evidence_is_not_accepted(parts, monkeypatch):
    from xiaocao.kol import recorded_parts
    from xiaocao.kol.enrichment_types import EnrichmentDiagnosticError

    service, item, _, _, _ = parts
    completed = advance_recorded_parts(service, item)
    media = Path(completed["media_path"])
    monkeypatch.setattr(
        recorded_parts, "_require_complete_recording_set",
        lambda *_: (_ for _ in ()).throw(EnrichmentDiagnosticError(
            "complete set unverified", category="provider_contract_error",
            code="recorded_parts_completeness_unverified", stage="recorded_catalog")),
    )
    with pytest.raises(EnrichmentDiagnosticError, match="complete set unverified"):
        verify_assembly(completed, item)
    assert media.is_file()
