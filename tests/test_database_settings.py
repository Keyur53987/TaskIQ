"""Connection resource bounds and verified TLS settings without external access."""
from contextlib import ExitStack
from pathlib import Path
import ssl
import pytest
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError
from sqlalchemy.pool import QueuePool
import database


def test_pool_has_a_real_upper_bound(tmp_path,monkeypatch):
    original=database.create_engine
    def sqlite_engine(url,**options):
        # Exercise QueuePool resource behavior on a real disposable database.
        options.pop('connect_args')
        return original('sqlite:///'+str(tmp_path/'pool.db'),poolclass=QueuePool,**{**options,'pool_timeout':.05})
    monkeypatch.setattr(database,'create_engine',sqlite_engine)
    monkeypatch.delenv('DATABASE_SSL_CA',raising=False)
    monkeypatch.setenv('DB_POOL_SIZE','2');monkeypatch.setenv('DB_MAX_OVERFLOW','1')
    engine=database.build_engine('postgresql://test:test@localhost/test')
    try:
        with ExitStack() as stack:
            for _ in range(3):stack.enter_context(engine.connect()).execute(text('SELECT 1'))
            with pytest.raises(TimeoutError):engine.connect()
        with engine.connect() as conn:assert conn.execute(text('SELECT 1')).scalar()==1
    finally:engine.dispose()


@pytest.mark.parametrize('name,value',[('DB_POOL_SIZE','0'),('DB_MAX_OVERFLOW','-1'),('DB_POOL_SIZE','invalid')])
def test_unbounded_or_invalid_pool_settings_are_rejected(monkeypatch,name,value):
    monkeypatch.setenv('DB_POOL_SIZE','2');monkeypatch.setenv('DB_MAX_OVERFLOW','1')
    monkeypatch.setenv(name,value)
    with pytest.raises(ValueError):database.build_engine('postgresql://test:test@localhost/test')


def test_database_ca_enforces_verified_tls(tmp_path,monkeypatch):
    # Public test CA, not a server credential or a private key saved to disk.
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes,serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,'test-only-ca')])
    ca=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1).not_valid_before(datetime.datetime(2026,1,1)).not_valid_after(datetime.datetime(2036,1,1)).add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True).sign(key,hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()
    monkeypatch.setenv('DATABASE_SSL_CA',ca)
    captured={}
    def fake_engine(url,**options):captured.update(options);return object()
    monkeypatch.setattr(database,'create_engine',fake_engine)
    database.build_engine('postgresql://test:test@localhost/test?sslmode=require')
    args=captured['connect_args']
    assert args['sslmode']=='verify-full'
    assert Path(args['sslrootcert']).read_text()==ca
    Path(args['sslrootcert']).unlink()


def test_invalid_ca_fails_before_opening_a_database_connection(monkeypatch):
    monkeypatch.setenv('DATABASE_SSL_CA','not a certificate')
    with pytest.raises(ssl.SSLError):database.build_engine('postgresql://test:test@localhost/test')
