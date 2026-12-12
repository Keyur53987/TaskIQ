"""Native Google Meet API client. Fixed hosts, bounded pages and no token logging."""
import os
import re
from datetime import datetime, timezone
import httpx
from cryptography.fernet import Fernet

SCOPE='https://www.googleapis.com/auth/meetings.space.readonly'


def enabled():
    return os.getenv('MEET_ENABLED','false').lower()=='true' and all(os.getenv(k) for k in ('MEET_GOOGLE_CLIENT_ID','MEET_GOOGLE_CLIENT_SECRET','INTEGRATION_ENCRYPTION_KEY'))


def cipher():
    return Fernet(os.environ['INTEGRATION_ENCRYPTION_KEY'].encode())


def refresh(encrypted):
    refresh_token=cipher().decrypt(encrypted.encode()).decode()
    with httpx.Client(timeout=10,follow_redirects=False) as client:
        result=client.post('https://oauth2.googleapis.com/token',data={'client_id':os.environ['MEET_GOOGLE_CLIENT_ID'],
            'client_secret':os.environ['MEET_GOOGLE_CLIENT_SECRET'],'refresh_token':refresh_token,'grant_type':'refresh_token'})
        result.raise_for_status()
        return result.json()['access_token']


def resource(value,pattern):
    if not isinstance(value,str) or not re.fullmatch(pattern,value):
        raise ValueError('Invalid Meet resource')
    return value


def pages(client,path,key,params=None,maximum=5):
    token=''
    for _ in range(maximum):
        result=client.get('https://meet.googleapis.com/v2/'+path,params={**(params or {}),'pageSize':100,**({'pageToken':token} if token else {})})
        result.raise_for_status()
        data=result.json()
        yield from data.get(key,[])
        token=data.get('nextPageToken','')
        if not token:
            return
    raise ValueError('Meet page limit reached; no partial transcript imported')


def next_transcript(access_token,meeting_code,since,seen):
    """Return at most one complete, unseen transcript; retry later when not ready."""
    resource(meeting_code,r'[a-z]{3}-[a-z]{4}-[a-z]{3}')
    since_iso=datetime.fromtimestamp(since,timezone.utc).isoformat().replace('+00:00','Z')
    with httpx.Client(timeout=10,follow_redirects=False,headers={'Authorization':'Bearer '+access_token}) as client:
        records=pages(client,'conferenceRecords','conferenceRecords',{'filter':f'space.meeting_code = "{meeting_code}" AND start_time >= "{since_iso}"'},maximum=3)
        for conference in records:
            if not conference.get('endTime'):
                continue
            parent=resource(conference.get('name'),r'conferenceRecords/[A-Za-z0-9_-]+')
            for transcript in pages(client,parent+'/transcripts','transcripts',maximum=3):
                name=resource(transcript.get('name'),r'conferenceRecords/[A-Za-z0-9_-]+/transcripts/[A-Za-z0-9_-]+')
                if name in seen or transcript.get('state')!='FILE_GENERATED':
                    continue
                lines=[]; size=0
                for entry in pages(client,name+'/entries','transcriptEntries',maximum=20):
                    # Participant resource identifiers are attribution, not guessed names.
                    text=entry.get('text','')
                    if not isinstance(text,str) or '\x00' in text:
                        raise ValueError('Invalid transcript content')
                    line=f"[{entry.get('startTime','')}] {entry.get('participant','Speaker')}: {text}"
                    size+=len(line)+1
                    if size>100000:
                        raise ValueError('Transcript exceeds the current 100,000-character planning limit')
                    lines.append(line)
                source='\n'.join(lines)
                if len(source)<10:
                    raise ValueError('Transcript is empty or unavailable')
                return {'name':name,'source':source,'day':datetime.fromisoformat(conference['startTime'].replace('Z','+00:00')).date()}
    return None
