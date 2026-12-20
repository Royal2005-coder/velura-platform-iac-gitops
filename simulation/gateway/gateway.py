"""One owner-authenticated HTTP request per systemd Unix socket connection."""
import json
import os
import re
import socket
import struct
import subprocess
from http.server import BaseHTTPRequestHandler


# One committed snapshot. Neither the question nor any client-supplied filter enters SQL.
RISK_SQL = """
begin read only;
set local statement_timeout = '5s';
with latest as (
  select job, cycle, day, report, report #>> '{model,model_version}' as version,
         (report #>> '{model,t_low}')::float8 as low,
         (report #>> '{model,t_high}')::float8 as high
    from runs order by cycle desc, day desc limit 1
), stats as (
  select count(*) as total, count(*) filter (where decision='approve') as approve,
         count(*) filter (where decision='step_up') as step_up,
         count(*) filter (where decision='decline') as decline,
         avg(score) as mean_score, max(score) as max_score,
         bool_and(d.cycle=r.cycle and d.version=r.version and d.decision=case
           when score>=high then 'decline' when score>=low then 'step_up' else 'approve' end) as consistent
    from latest r join decisions d using(job)
), signals as (
  select count(*) as alerts from latest join alerts using(job)
)
select json_build_object('job',job, 'day',day, 'cycle',cycle, 'model_version',version,
  'authorizations',total, 'decisions',json_build_object('approve',approve,'step_up',step_up,'decline',decline),
  'takeover_alerts',alerts, 'mean_score',mean_score, 'max_score',max_score,
  'step_up_at',low, 'decline_at',high)
from latest cross join stats cross join signals
where consistent and total>0 and low>=0 and high>=low and high<=1
  and total=(report->>'authorizations')::int and alerts=(report->>'takeovers')::int
  and approve=coalesce((report #>> '{decisions,approve}')::int,0)
  and step_up=coalesce((report #>> '{decisions,step_up}')::int,0)
  and decline=coalesce((report #>> '{decisions,decline}')::int,0);
commit;
"""


def risk_agent():
    data = subprocess.check_output([
        'kubectl', '-n', 'velura-sim', 'exec', 'deploy/pg', '--',
        'psql', '-XAtq', '-v', 'ON_ERROR_STOP=1', '-U', 'replay', '-d', 'simulation', '-c', RISK_SQL,
    ], timeout=20)
    result = json.loads(data)
    counts = result['decisions']
    result['answer'] = (
        f"Synthetic replay {result['day']}: {counts['approve']} approved, {counts['step_up']} "
        f"required additional verification and {counts['decline']} declined out of "
        f"{result['authorizations']} authorizations. Scores at or above {result['decline_at']} "
        f"trigger decline; otherwise scores at or above {result['step_up_at']} trigger verification. "
        f"{result['takeover_alerts']} account takeover alerts. These are not confirmed fraud cases "
        "or an explanation of an individual transaction."
    )
    return result


def policy_agent(question):
    data = subprocess.check_output([
        'flock', '-w', '600', '/tmp/velura-phase.lock', 'bash', 'policy.sh',
    ], input=question.encode(), timeout=810)
    return json.loads(data)


class Support(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        # Do not persist client-controlled request lines or headers in the user journal.
        pass

    def reply(self, status, **data):
        body = json.dumps(data, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        peer = self.connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('iII'))
        if struct.unpack('iII', peer)[1] != os.getuid():
            return self.reply(403, error='Owner credentials required')
        if self.path != '/v1/support':
            return self.reply(404, error='Unknown endpoint')
        if self.headers.get_content_type() != 'application/json':
            return self.reply(415, error='Use application/json')
        lengths = self.headers.get_all('Content-Length', [])
        if ('Transfer-Encoding' in self.headers or len(lengths) != 1
                or not re.fullmatch('[0-9]{1,4}', lengths[0]) or int(lengths[0]) > 2048):
            return self.reply(413, error='Provide a JSON body of at most 2048 bytes')
        try:
            request = json.loads(self.rfile.read(int(lengths[0])).decode())
        except (ValueError, RecursionError):
            return self.reply(400, error='Malformed JSON')
        if not isinstance(request, dict) or request.keys() - {'agent', 'question'}:
            return self.reply(400, error='Only agent and question are accepted')
        agent = request.get('agent', 'team')
        if agent not in ('policy', 'risk', 'team') or (agent == 'risk' and 'question' in request):
            return self.reply(400, error='Use risk without a question, or policy/team with a question')
        question = request.get('question')
        if agent != 'risk' and (not isinstance(question, str) or not 1 <= len(question) <= 250
                                or not question.strip() or not question.isprintable() or '<|' in question
                                or re.search(r'(?:\d[ -]?){8}', question)):
            return self.reply(400, error='Use a short synthetic policy question without account numbers')

        results = {}
        try:
            if agent != 'risk':
                results['policy'] = policy_agent(question)
            if agent != 'policy':
                results['risk'] = risk_agent()
        except (subprocess.SubprocessError, json.JSONDecodeError):
            return self.reply(503, error='Agent busy or verified evidence unavailable')
        self.reply(200, **results)


if __name__ == '__main__':
    with socket.socket(fileno=0) as connection:
        Support(connection, ('local', 0), None)
