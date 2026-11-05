"""Explicit authenticated creators for pre-S3 lifecycle fixtures (never a runtime bypass)."""
import importlib
from types import SimpleNamespace
from contextlib import contextmanager


def install_principal(test,package,client=None):
    auth=importlib.import_module(package+'.principal_auth')
    auth.AUTHORITY=auth.Authority('fixture-local-admin')
    principal=auth.AUTHORITY.authenticate('fixture-local-admin')
    scope=auth.scope(principal);scope.__enter__();test.addCleanup(scope.__exit__,None,None,None)
    test.fixture_auth=auth;test.fixture_principal=principal;test.owner_id=principal['owner_principal_id']
    if client is not None:
        # This client module is an explicit trusted actor double used by old S2
        # mutex/process tests, not the production transport authentication layer.
        client.owner_key=lambda:test.owner_id
        client.snapshot=lambda:{**client.identity(),**dict(principal)}
        client.is_record_owner=lambda row:row.get('slot_owner_principal_id',row.get('owner_principal_id',row.get('principal_id')))==test.owner_id
    return auth


def stamp_store(test,db,client):
    reserve=db.reserve
    def owned_reserve(*args,**kwargs):
        kwargs.setdefault('client_key',test.owner_id)
        row,fresh=reserve(*args,**kwargs)
        row.setdefault('creator',client.snapshot())
        return row,fresh
    def owned_write(row):
        row.setdefault('creator',client.snapshot());return type(db).write(db,row)
    db.reserve=owned_reserve;db.write=owned_write


@contextmanager
def wrapping_only(*args):
    # Registry result/schema tests deliberately isolate authority. Actual S3
    # registry+HTTP authority gates live in test_s3_dispatch with real Authority.
    state={'success':False};yield state

WRAPPING_AUTHORITY=SimpleNamespace(fast_check=lambda *args:None,admit=wrapping_only)


def retain_owned(test,process):
    """Keep the actual Popen until explicit wait/reader/pipe postconditions, even setup failure."""
    readers=[]
    def cleanup():
        import json,os
        from pathlib import Path
        if process.poll() is None:process.kill()
        process.wait(timeout=5)
        for reader in readers:
            if reader.ident is not None:reader.join(timeout=5)
        closed=all(not reader.is_alive() for reader in readers)
        for pipe in (process.stdin,process.stdout,process.stderr):
            if pipe is not None:pipe.close()
        path=os.environ.get('BRIDGE_GPU_TEST_LEDGER')
        if path:
            with Path(path).open('a',encoding='utf-8') as handle:
                handle.write(json.dumps({'fixture':'legacy-retained','pid':process.pid,'exit_code':process.returncode,
                    'wait_completed':True,'drainer_closed':closed,'pipes_closed':True})+'\n')
        test.assertTrue(closed,'owned process log reader did not finish')
        test.assertIsNotNone(process.returncode)
    test.addCleanup(cleanup)
    return readers.append
