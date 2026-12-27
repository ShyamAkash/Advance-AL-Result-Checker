"""Database-backed session presence; never a count of TCP connections or unique humans."""


class MonitoringStore:
    def record_session(self, sid, role, expiry, agent=''):
        with self.transaction() as conn:
            conn.execute('''INSERT INTO result_sessions(sid,role,expires_at,agent)
                VALUES (%s,%s,to_timestamp(%s),%s) ON CONFLICT(sid) DO NOTHING''',
                (sid,role,expiry,agent[:300]))
            # Bound diagnostic retention. Presence and flow cleanup work across Vercel instances.
            conn.execute("DELETE FROM result_sessions WHERE last_seen<now()-interval '7 days'")
            conn.execute('DELETE FROM result_microsoft_flows WHERE expires_at<now()')
            conn.execute('''DELETE FROM result_nonecap_keys k USING result_sessions s
                WHERE k.sid=s.sid AND (s.signed_out OR s.expires_at<=now())''')
            conn.execute('''DELETE FROM result_nonecap_worker_keys k USING result_sessions s
                WHERE k.sid=s.sid AND (s.signed_out OR s.expires_at<=now())''')

    def presence(self, sid, role, expiry, worker_id, file_id, page, visible, agent='', leaving=False):
        # Refresh presence without opening another connection and running
        # global credential/session cleanup on every heartbeat.
        with self.transaction() as conn:
            session = conn.execute('''INSERT INTO result_sessions(sid,role,expires_at,agent)
                VALUES (%s,%s,to_timestamp(%s),%s)
                ON CONFLICT(sid) DO UPDATE SET last_seen=now()
                WHERE NOT result_sessions.signed_out AND result_sessions.expires_at>now()
                RETURNING sid''',(sid,role,expiry,agent[:300])).fetchone()
            if not session:
                return False
            if leaving:
                conn.execute('DELETE FROM result_presence WHERE sid=%s AND worker_id=%s',(sid,worker_id))
                return True
            if file_id and not conn.execute('SELECT 1 FROM result_files WHERE id=%s',(file_id,)).fetchone():
                file_id=None
            conn.execute('''INSERT INTO result_presence(sid,worker_id,file_id,page,visible)
                VALUES (%s,%s,%s,%s,%s) ON CONFLICT(sid,worker_id) DO UPDATE
                SET file_id=excluded.file_id,page=excluded.page,visible=excluded.visible,last_seen=now()''',
                (sid,worker_id,file_id,page,visible))
        return True

    def session_active(self, sid):
        with self.transaction() as conn:
            return bool(conn.execute('SELECT 1 FROM result_sessions WHERE sid=%s AND NOT signed_out AND expires_at>now()',(sid,)).fetchone())

    def end_session(self, sid):
        with self.transaction() as conn:
            conn.execute('UPDATE result_sessions SET signed_out=TRUE,last_seen=now() WHERE sid=%s',(sid,))
            conn.execute('DELETE FROM result_presence WHERE sid=%s',(sid,))
            conn.execute('DELETE FROM result_microsoft_flows WHERE sid=%s',(sid,))
            conn.execute('DELETE FROM result_nonecap_keys WHERE sid=%s',(sid,))
            conn.execute('DELETE FROM result_nonecap_worker_keys WHERE sid=%s',(sid,))

    def dashboard(self):
        with self.transaction(snapshot=True) as conn:
            sessions=conn.execute('''SELECT s.sid,s.role,s.created_at,s.last_seen,s.expires_at,s.signed_out,s.agent,
                count(p.worker_id)::int AS tabs,
                count(p.worker_id) FILTER(WHERE p.visible)::int AS visible_tabs
                FROM result_sessions s LEFT JOIN result_presence p ON p.sid=s.sid
                  AND p.last_seen>now()-interval '75 seconds'
                WHERE s.last_seen>now()-interval '24 hours'
                GROUP BY s.sid ORDER BY s.last_seen DESC LIMIT 200''').fetchall()
            tabs=conn.execute('''SELECT p.sid,p.worker_id,p.file_id,f.name AS file_name,p.page,p.visible,p.last_seen,
                i.nic,i.lease_until FROM result_presence p JOIN result_sessions s ON s.sid=p.sid
                LEFT JOIN result_files f ON f.id=p.file_id
                LEFT JOIN result_items i ON i.lease_owner=p.sid||':'||p.worker_id::text
                   AND i.lease_until>now()
                WHERE p.last_seen>now()-interval '75 seconds' AND NOT s.signed_out AND s.expires_at>now()
                ORDER BY p.last_seen DESC''').fetchall()
            leases=conn.execute('''SELECT file_id,count(*)::int AS editing FROM result_items
                WHERE lease_until>now() GROUP BY file_id''').fetchall()
            totals=conn.execute('''SELECT count(*)::int AS files,
                coalesce(sum(revision-excel_revision) FILTER(WHERE revision>excel_revision AND blob_removed_at IS NULL),0)::int AS pending_revisions
                FROM result_files WHERE deleted_at IS NULL''').fetchone()
            work=conn.execute('''SELECT count(*) FILTER(WHERE status='complete')::int AS complete,
                count(*) FILTER(WHERE status='partial')::int AS partial,
                count(*) FILTER(WHERE status='invalid')::int AS invalid,
                count(*) FILTER(WHERE status='error')::int AS errors,
                count(*) FILTER(WHERE status IN ('pending','partial','error'))::int AS remaining
                FROM result_items WHERE file_id IN (SELECT id FROM result_files WHERE deleted_at IS NULL)''').fetchone()
            links=conn.execute('''SELECT l.file_id,l.connection_id,l.synced_revision,l.last_synced_at,l.sync_error,
                l.web_url FROM result_onedrive_files l''').fetchall()
            connections=conn.execute('''SELECT c.id,c.display_name,c.email,c.provider,c.connected_at,c.refreshed_at,
                count(l.file_id)::int AS files FROM result_onedrive_connections c
                LEFT JOIN result_onedrive_files l ON l.connection_id=c.id GROUP BY c.id ORDER BY c.connected_at DESC''').fetchall()
        # Never expose session credentials or OAuth caches. These short labels are display-only.
        import hashlib
        label=lambda sid:hashlib.sha256(sid.encode()).hexdigest()[:12]
        for row in sessions:
            row['session']=label(row.pop('sid'))
            row['online']=bool(row['tabs'] and not row['signed_out'] and row['expires_at'].timestamp()>__import__('time').time())
        for row in tabs:
            row['session']=label(row.pop('sid'))
        files=self.list_files(admin=True)
        for file in files:
            relevant=[t for t in tabs if str(t['file_id'])==file['id']]
            file['sessions']=len({t['session'] for t in relevant})
            file['tabs']=len(relevant)
            file['editing']=next((r['editing'] for r in leases if str(r['file_id'])==file['id']),0)
            file['onedrive']=next((r for r in links if str(r['file_id'])==file['id']),None)
        return {'sessions':sessions,'tabs':tabs,'files':files,'connections':connections,
                'counts':{**totals,**work,'online_sessions':len({t['session'] for t in tabs}),
                          'tabs':len(tabs),'editing':sum(r['editing'] for r in leases)},'presence_seconds':75}
