import sqlite3
import os
from flask import Flask, render_template, request, jsonify, redirect, url_for, g

app = Flask(__name__)
DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'golf.db')


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript('''
        CREATE TABLE IF NOT EXISTS players (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            handicap INTEGER NOT NULL DEFAULT 0,
            team TEXT NOT NULL CHECK(team IN ('ulster', 'munster'))
        );
        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS holes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL REFERENCES courses(id),
            hole_number INTEGER NOT NULL,
            par INTEGER NOT NULL,
            stroke_index INTEGER NOT NULL,
            UNIQUE(course_id, hole_number)
        );
        CREATE TABLE IF NOT EXISTS rounds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_number INTEGER NOT NULL UNIQUE,
            course_id INTEGER REFERENCES courses(id)
        );
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            round_id INTEGER NOT NULL REFERENCES rounds(id),
            player_ulster_id INTEGER NOT NULL REFERENCES players(id),
            player_munster_id INTEGER NOT NULL REFERENCES players(id),
            status TEXT NOT NULL DEFAULT 'in_progress' CHECK(status IN ('in_progress', 'complete'))
        );
        CREATE TABLE IF NOT EXISTS scores (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id INTEGER NOT NULL REFERENCES matches(id),
            hole_id INTEGER NOT NULL REFERENCES holes(id),
            player_id INTEGER NOT NULL REFERENCES players(id),
            gross_score INTEGER NOT NULL,
            UNIQUE(match_id, hole_id, player_id)
        );
    ''')
    # Ensure rounds 1-3 exist
    for rn in [1, 2, 3]:
        existing = db.execute('SELECT id FROM rounds WHERE round_number = ?', (rn,)).fetchone()
        if not existing:
            db.execute('INSERT INTO rounds (round_number) VALUES (?)', (rn,))
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_match_status(db, match_id):
    """Calculate current match play status for a match."""
    match = db.execute('''
        SELECT m.*, r.round_number, r.course_id,
               pu.name as ulster_name, pu.handicap as ulster_hcp,
               pm.name as munster_name, pm.handicap as munster_hcp
        FROM matches m
        JOIN rounds r ON m.round_id = r.id
        JOIN players pu ON m.player_ulster_id = pu.id
        JOIN players pm ON m.player_munster_id = pm.id
        WHERE m.id = ?
    ''', (match_id,)).fetchone()

    if not match or not match['course_id']:
        return None

    holes = db.execute('''
        SELECT * FROM holes WHERE course_id = ? ORDER BY hole_number
    ''', (match['course_id'],)).fetchall()

    if not holes:
        return None

    # Handicap strokes: higher hcp player gets difference on lowest SI holes
    hcp_diff = abs(match['ulster_hcp'] - match['munster_hcp'])
    ulster_gets_strokes = match['ulster_hcp'] > match['munster_hcp']
    munster_gets_strokes = match['munster_hcp'] > match['ulster_hcp']

    # Build set of hole_ids where each player gets a stroke
    stroke_holes_ulster = set()
    stroke_holes_munster = set()
    if hcp_diff > 0:
        sorted_by_si = sorted(holes, key=lambda h: h['stroke_index'])
        for i in range(min(hcp_diff, len(sorted_by_si))):
            if ulster_gets_strokes:
                stroke_holes_ulster.add(sorted_by_si[i]['id'])
            else:
                stroke_holes_munster.add(sorted_by_si[i]['id'])

    # Calculate hole-by-hole results
    ulster_up = 0
    holes_played = 0
    last_hole_played = 0
    match_decided = False
    match_decided_on_hole = 0

    for hole in holes:
        ulster_score = db.execute(
            'SELECT gross_score FROM scores WHERE match_id=? AND hole_id=? AND player_id=?',
            (match_id, hole['id'], match['player_ulster_id'])
        ).fetchone()
        munster_score = db.execute(
            'SELECT gross_score FROM scores WHERE match_id=? AND hole_id=? AND player_id=?',
            (match_id, hole['id'], match['player_munster_id'])
        ).fetchone()

        if not ulster_score or not munster_score:
            continue

        holes_played += 1
        last_hole_played = hole['hole_number']

        u_net = ulster_score['gross_score'] - (1 if hole['id'] in stroke_holes_ulster else 0)
        m_net = munster_score['gross_score'] - (1 if hole['id'] in stroke_holes_munster else 0)

        if u_net < m_net:
            ulster_up += 1
        elif m_net < u_net:
            ulster_up -= 1

        # Check if match is decided (lead > holes remaining)
        holes_remaining = 18 - hole['hole_number']
        if abs(ulster_up) > holes_remaining and not match_decided:
            match_decided = True
            match_decided_on_hole = hole['hole_number']

    total_holes = len(holes)

    # Format status text
    if holes_played == 0:
        status_text = "Not started"
        result = None
    elif match_decided:
        margin = abs(ulster_up)
        holes_left_when_decided = 18 - match_decided_on_hole
        winner_name = match['ulster_name'] if ulster_up > 0 else match['munster_name']
        if holes_left_when_decided == 0:
            status_text = f"{winner_name} wins 1UP"
        else:
            status_text = f"{winner_name} wins {margin}&{holes_left_when_decided}"
        result = 'ulster' if ulster_up > 0 else 'munster'
    elif holes_played == total_holes:
        if ulster_up > 0:
            status_text = f"{match['ulster_name']} wins {ulster_up}UP"
            result = 'ulster'
        elif ulster_up < 0:
            status_text = f"{match['munster_name']} wins {abs(ulster_up)}UP"
            result = 'munster'
        else:
            status_text = "Halved"
            result = 'halved'
    else:
        if ulster_up > 0:
            status_text = f"{match['ulster_name']} {ulster_up}UP thru {last_hole_played}"
        elif ulster_up < 0:
            status_text = f"{match['munster_name']} {abs(ulster_up)}UP thru {last_hole_played}"
        else:
            status_text = f"A/S thru {last_hole_played}"
        result = None

    return {
        'match': match,
        'status_text': status_text,
        'ulster_up': ulster_up,
        'holes_played': holes_played,
        'last_hole_played': last_hole_played,
        'result': result,
        'match_decided': match_decided,
        'stroke_holes_ulster': stroke_holes_ulster,
        'stroke_holes_munster': stroke_holes_munster,
    }


def get_team_scores(db):
    """Calculate overall team scores across all matches."""
    ulster_points = 0.0
    munster_points = 0.0
    matches = db.execute('SELECT id FROM matches').fetchall()
    for m in matches:
        status = get_match_status(db, m['id'])
        if status and status['result']:
            if status['result'] == 'ulster':
                ulster_points += 1
            elif status['result'] == 'munster':
                munster_points += 1
            elif status['result'] == 'halved':
                ulster_points += 0.5
                munster_points += 0.5
    return ulster_points, munster_points


def format_points(pts):
    """Format points as integer if whole, else one decimal."""
    if pts == int(pts):
        return str(int(pts))
    return f"{pts:.1f}"


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route('/')
def scoreboard():
    db = get_db()
    ulster_pts, munster_pts = get_team_scores(db)

    rounds_data = []
    for rn in [1, 2, 3]:
        rd = db.execute('SELECT * FROM rounds WHERE round_number = ?', (rn,)).fetchone()
        course = None
        if rd and rd['course_id']:
            course = db.execute('SELECT * FROM courses WHERE id = ?', (rd['course_id'],)).fetchone()
        matches = db.execute('''
            SELECT m.id FROM matches m
            JOIN rounds r ON m.round_id = r.id
            WHERE r.round_number = ?
        ''', (rn,)).fetchall()
        match_statuses = []
        for m in matches:
            ms = get_match_status(db, m['id'])
            if ms:
                match_statuses.append(ms)
        rounds_data.append({
            'round_number': rn,
            'course': course,
            'matches': match_statuses,
        })

    return render_template('scoreboard.html',
                           ulster_pts=format_points(ulster_pts),
                           munster_pts=format_points(munster_pts),
                           rounds=rounds_data)


@app.route('/setup')
def setup():
    db = get_db()
    players = db.execute('SELECT * FROM players ORDER BY team, name').fetchall()
    courses = db.execute('SELECT * FROM courses').fetchall()
    rounds_data = []
    for rn in [1, 2, 3]:
        rd = db.execute('SELECT * FROM rounds WHERE round_number = ?', (rn,)).fetchone()
        matches = db.execute('''
            SELECT m.*, pu.name as ulster_name, pm.name as munster_name
            FROM matches m
            JOIN players pu ON m.player_ulster_id = pu.id
            JOIN players pm ON m.player_munster_id = pm.id
            WHERE m.round_id = ?
        ''', (rd['id'],)).fetchall()
        rounds_data.append({
            'round': rd,
            'matches': matches,
        })

    ulster = [p for p in players if p['team'] == 'ulster']
    munster = [p for p in players if p['team'] == 'munster']

    # Get holes for each course
    courses_with_holes = []
    for c in courses:
        holes = db.execute('SELECT * FROM holes WHERE course_id = ? ORDER BY hole_number', (c['id'],)).fetchall()
        courses_with_holes.append({'course': c, 'holes': holes})

    return render_template('setup.html',
                           ulster=ulster, munster=munster,
                           courses=courses_with_holes,
                           rounds=rounds_data)


@app.route('/api/players', methods=['POST'])
def add_player():
    db = get_db()
    data = request.json
    name = data.get('name', '').strip()
    handicap = int(data.get('handicap', 0))
    team = data.get('team', '')
    if not name or team not in ('ulster', 'munster'):
        return jsonify({'error': 'Invalid data'}), 400
    db.execute('INSERT INTO players (name, handicap, team) VALUES (?, ?, ?)',
               (name, handicap, team))
    db.commit()
    return jsonify({'ok': True})


@app.route('/api/players/<int:player_id>', methods=['DELETE'])
def delete_player(player_id):
    db = get_db()
    db.execute('DELETE FROM players WHERE id = ?', (player_id,))
    db.commit()
    return jsonify({'ok': True})


@app.route('/api/players/<int:player_id>', methods=['PUT'])
def update_player(player_id):
    db = get_db()
    data = request.json
    name = data.get('name', '').strip()
    handicap = int(data.get('handicap', 0))
    if not name:
        return jsonify({'error': 'Invalid data'}), 400
    db.execute('UPDATE players SET name=?, handicap=? WHERE id=?', (name, handicap, player_id))
    db.commit()
    return jsonify({'ok': True})


@app.route('/api/courses', methods=['POST'])
def add_course():
    db = get_db()
    data = request.json
    name = data.get('name', '').strip()
    holes_data = data.get('holes', [])
    if not name or len(holes_data) != 18:
        return jsonify({'error': 'Need course name and 18 holes'}), 400

    # Validate stroke indices are 1-18 unique
    sis = [h['stroke_index'] for h in holes_data]
    if sorted(sis) != list(range(1, 19)):
        return jsonify({'error': 'Stroke indices must be 1-18 unique'}), 400

    cur = db.execute('INSERT INTO courses (name) VALUES (?)', (name,))
    course_id = cur.lastrowid
    for h in holes_data:
        db.execute('INSERT INTO holes (course_id, hole_number, par, stroke_index) VALUES (?, ?, ?, ?)',
                   (course_id, h['hole_number'], h['par'], h['stroke_index']))
    db.commit()
    return jsonify({'ok': True, 'course_id': course_id})


@app.route('/api/courses/<int:course_id>', methods=['DELETE'])
def delete_course(course_id):
    db = get_db()
    db.execute('DELETE FROM holes WHERE course_id = ?', (course_id,))
    db.execute('DELETE FROM courses WHERE id = ?', (course_id,))
    db.commit()
    return jsonify({'ok': True})


@app.route('/api/rounds/<int:round_number>/course', methods=['POST'])
def set_round_course(round_number):
    db = get_db()
    data = request.json
    course_id = data.get('course_id')
    db.execute('UPDATE rounds SET course_id = ? WHERE round_number = ?', (course_id, round_number))
    db.commit()
    return jsonify({'ok': True})


@app.route('/api/rounds/<int:round_number>/matches', methods=['POST'])
def set_round_matches(round_number):
    db = get_db()
    data = request.json
    matchups = data.get('matchups', [])
    rd = db.execute('SELECT id FROM rounds WHERE round_number = ?', (round_number,)).fetchone()
    if not rd:
        return jsonify({'error': 'Round not found'}), 404

    # Delete existing matches and their scores for this round
    existing = db.execute('SELECT id FROM matches WHERE round_id = ?', (rd['id'],)).fetchall()
    for m in existing:
        db.execute('DELETE FROM scores WHERE match_id = ?', (m['id'],))
    db.execute('DELETE FROM matches WHERE round_id = ?', (rd['id'],))

    for mu in matchups:
        db.execute('INSERT INTO matches (round_id, player_ulster_id, player_munster_id) VALUES (?, ?, ?)',
                   (rd['id'], mu['ulster_id'], mu['munster_id']))
    db.commit()
    return jsonify({'ok': True})


@app.route('/match/<int:match_id>')
def match_scoring(match_id):
    db = get_db()
    match = db.execute('''
        SELECT m.*, r.round_number, r.course_id,
               pu.name as ulster_name, pu.handicap as ulster_hcp,
               pm.name as munster_name, pm.handicap as munster_hcp
        FROM matches m
        JOIN rounds r ON m.round_id = r.id
        JOIN players pu ON m.player_ulster_id = pu.id
        JOIN players pm ON m.player_munster_id = pm.id
        WHERE m.id = ?
    ''', (match_id,)).fetchone()

    if not match or not match['course_id']:
        return redirect(url_for('scoreboard'))

    holes = db.execute('''
        SELECT * FROM holes WHERE course_id = ? ORDER BY hole_number
    ''', (match['course_id'],)).fetchall()

    # Handicap calculation
    hcp_diff = abs(match['ulster_hcp'] - match['munster_hcp'])
    ulster_gets_strokes = match['ulster_hcp'] > match['munster_hcp']

    sorted_by_si = sorted(holes, key=lambda h: h['stroke_index'])
    stroke_hole_ids = set()
    for i in range(min(hcp_diff, len(sorted_by_si))):
        stroke_hole_ids.add(sorted_by_si[i]['id'])

    # Get existing scores
    scores = {}
    rows = db.execute('''
        SELECT hole_id, player_id, gross_score FROM scores WHERE match_id = ?
    ''', (match_id,)).fetchall()
    for row in rows:
        scores[(row['hole_id'], row['player_id'])] = row['gross_score']

    hole_data = []
    for hole in holes:
        gets_stroke_ulster = hole['id'] in stroke_hole_ids and ulster_gets_strokes
        gets_stroke_munster = hole['id'] in stroke_hole_ids and not ulster_gets_strokes
        hole_data.append({
            'id': hole['id'],
            'number': hole['hole_number'],
            'par': hole['par'],
            'si': hole['stroke_index'],
            'ulster_stroke': gets_stroke_ulster,
            'munster_stroke': gets_stroke_munster,
            'ulster_score': scores.get((hole['id'], match['player_ulster_id'])),
            'munster_score': scores.get((hole['id'], match['player_munster_id'])),
        })

    status = get_match_status(db, match_id)

    return render_template('match.html',
                           match=match,
                           holes=hole_data,
                           status=status)


@app.route('/api/score', methods=['POST'])
def save_score():
    db = get_db()
    data = request.json
    match_id = data['match_id']
    hole_id = data['hole_id']
    player_id = data['player_id']
    gross_score = data.get('gross_score')

    if gross_score is None or gross_score == '':
        db.execute('DELETE FROM scores WHERE match_id=? AND hole_id=? AND player_id=?',
                   (match_id, hole_id, player_id))
    else:
        gross_score = int(gross_score)
        existing = db.execute(
            'SELECT id FROM scores WHERE match_id=? AND hole_id=? AND player_id=?',
            (match_id, hole_id, player_id)
        ).fetchone()
        if existing:
            db.execute('UPDATE scores SET gross_score=? WHERE id=?', (gross_score, existing['id']))
        else:
            db.execute('INSERT INTO scores (match_id, hole_id, player_id, gross_score) VALUES (?, ?, ?, ?)',
                       (match_id, hole_id, player_id, gross_score))
    db.commit()

    # Check if match is complete (all 18 holes scored for both players)
    match = db.execute('SELECT * FROM matches WHERE id = ?', (match_id,)).fetchone()
    rd = db.execute('SELECT * FROM rounds WHERE id = ?', (match['round_id'],)).fetchone()
    total_holes = db.execute('SELECT COUNT(*) as c FROM holes WHERE course_id = ?',
                             (rd['course_id'],)).fetchone()['c']
    scored = db.execute('''
        SELECT COUNT(DISTINCT hole_id) as c FROM scores
        WHERE match_id = ? AND player_id IN (?, ?)
        GROUP BY hole_id HAVING COUNT(*) = 2
    ''', (match_id, match['player_ulster_id'], match['player_munster_id'])).fetchall()

    status_info = get_match_status(db, match_id)

    # Auto-complete if all holes scored or match decided early
    if len(scored) == total_holes or (status_info and status_info['match_decided']):
        db.execute('UPDATE matches SET status = "complete" WHERE id = ?', (match_id,))
        db.commit()

    return jsonify({
        'ok': True,
        'status': status_info['status_text'] if status_info else '',
        'result': status_info['result'] if status_info else None,
    })


@app.route('/api/match/<int:match_id>/status')
def match_status_api(match_id):
    db = get_db()
    status = get_match_status(db, match_id)
    if not status:
        return jsonify({'status_text': 'Not started', 'result': None})
    return jsonify({
        'status_text': status['status_text'],
        'result': status['result'],
        'ulster_up': status['ulster_up'],
        'holes_played': status['holes_played'],
    })


@app.route('/leaderboard')
def leaderboard():
    db = get_db()
    ulster_pts, munster_pts = get_team_scores(db)

    rounds_results = []
    for rn in [1, 2, 3]:
        rd = db.execute('SELECT * FROM rounds WHERE round_number = ?', (rn,)).fetchone()
        course = None
        if rd and rd['course_id']:
            course = db.execute('SELECT * FROM courses WHERE id = ?', (rd['course_id'],)).fetchone()
        matches = db.execute('''
            SELECT m.id FROM matches m WHERE m.round_id = ?
        ''', (rd['id'],)).fetchall()
        match_results = []
        for m in matches:
            ms = get_match_status(db, m['id'])
            if ms:
                match_results.append(ms)
        rounds_results.append({
            'round_number': rn,
            'course': course,
            'matches': match_results,
        })

    # Determine overall winner
    winner = None
    if ulster_pts >= 5:
        winner = 'Ulster'
    elif munster_pts >= 5:
        winner = 'Munster'

    return render_template('leaderboard.html',
                           ulster_pts=format_points(ulster_pts),
                           munster_pts=format_points(munster_pts),
                           rounds=rounds_results,
                           winner=winner)


@app.route('/api/reset', methods=['POST'])
def reset_all():
    db = get_db()
    db.executescript('''
        DELETE FROM scores;
        DELETE FROM matches;
        DELETE FROM holes;
        DELETE FROM courses;
        DELETE FROM players;
        UPDATE rounds SET course_id = NULL;
    ''')
    db.commit()
    return jsonify({'ok': True})


if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5001, debug=True)
