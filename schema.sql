-- South Asian Competitive Arts Archive schema.
-- Almost every column is nullable on purpose: the source data is incomplete,
-- and a partial fact (team X competed at Y) is still worth keeping.

PRAGMA foreign_keys = ON;

-- Every column named data_ref says where a record is defined in this repo
-- ("data/results/awards.csv id 41", "data/teams.csv line 8", or "ekta <id>"): the
-- place to edit it. The files with one fact per row (results, event designations)
-- give each row an id; the others are pointed at by line (see sacaa/ids.py).
-- Where a fact comes from is recorded separately, as citations of sources.

-- A source of information: a video, results post, website, program, the
-- original compiled spreadsheet, ... Curated in data/sources.csv; a URL cited
-- directly in a data file is added here automatically (with no key).
CREATE TABLE source (
    id         INTEGER PRIMARY KEY,
    key        TEXT UNIQUE,            -- short name used in data files: "asa-xlsx"
    type       TEXT,                   -- video, social post, website, article, program, spreadsheet, ...
    title      TEXT,
    url        TEXT UNIQUE,
    author     TEXT,                   -- person or organization that published it
    published  TEXT,                   -- date, as precise as known
    retrieved  TEXT,                   -- day it was looked at (data/sources.csv): what it said then is what's cited
    first_committed TEXT,              -- day its URL was first committed to a data file (git); stands in for retrieved
    notes      TEXT,
    CHECK (key IS NOT NULL OR url IS NOT NULL)
);

CREATE TABLE circuit (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    slug          TEXT NOT NULL UNIQUE,
    ekta_circuit  TEXT UNIQUE          -- Ekta's CircuitType value: aCappella, bollywood, ...
);

-- An organization that runs a circuit (e.g. ASA for a cappella).
CREATE TABLE circuit_manager (
    id            INTEGER PRIMARY KEY,
    abbreviation  TEXT UNIQUE,
    name          TEXT UNIQUE,
    website       TEXT,
    notes         TEXT,
    CHECK (abbreviation IS NOT NULL OR name IS NOT NULL)
);

-- Which manager ran which circuit, and when. A manager can run several
-- circuits or return after a gap (several rows), and terms may overlap.
CREATE TABLE circuit_manager_term (
    id                  INTEGER PRIMARY KEY,
    circuit_id          INTEGER NOT NULL REFERENCES circuit(id),
    circuit_manager_id  INTEGER NOT NULL REFERENCES circuit_manager(id),
    start_season        TEXT,       -- "2016-17"; NULL = unknown
    start_year          INTEGER,    -- 2016, for comparisons
    end_season          TEXT,       -- NULL = still active
    end_year            INTEGER,
    notes               TEXT,
    CHECK (start_year IS NULL OR end_year IS NULL OR start_year <= end_year)
);

-- A status a manager can give an event ("Bid", ...).
-- Each manager has its own list; two managers' "Bid" are different designations.
CREATE TABLE designation (
    id                  INTEGER PRIMARY KEY,
    circuit_manager_id  INTEGER NOT NULL REFERENCES circuit_manager(id),
    name                TEXT NOT NULL,
    description         TEXT,
    UNIQUE (circuit_manager_id, name),
    UNIQUE (id, circuit_manager_id)     -- target for event_designation's composite key
);

-- Teams and competitions both point here, so a school is the same record
-- wherever it appears. Curated in data/schools.csv.
CREATE TABLE school (
    id          INTEGER PRIMARY KEY,
    short_name  TEXT NOT NULL UNIQUE,   -- as used in data files and team names: TAMU, UCLA, ...
    name        TEXT,                   -- full name
    city        TEXT,
    state       TEXT,                   -- two-letter postal code
    latitude    REAL CHECK (latitude BETWEEN -90 AND 90),     -- campus location, for maps
    longitude   REAL CHECK (longitude BETWEEN -180 AND 180),
    notes       TEXT
);

-- Other names for a school (e.g. "UC Irvine", "The Ohio State University"), so
-- data files and Ekta affiliations can use them. Curated in data/schools.csv.
CREATE TABLE school_alias (
    alias      TEXT PRIMARY KEY,
    school_id  INTEGER NOT NULL REFERENCES school(id)
);

-- A venue whose position is known (data/venues.csv), so an event held there can be
-- placed on the map. Events link to it by their venue's name or one of its aliases.
CREATE TABLE venue (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    latitude   REAL CHECK (latitude BETWEEN -90 AND 90),
    longitude  REAL CHECK (longitude BETWEEN -180 AND 180),
    notes      TEXT
);

-- Other names for a venue ("The Englert Theater", "MIT Kresge Auditorium").
CREATE TABLE venue_alias (
    alias     TEXT PRIMARY KEY,
    venue_id  INTEGER NOT NULL REFERENCES venue(id)
);

-- A team's lasting identity (Ekta: an Organization with team instances).
-- Its location is its school's. The details below come from the team's latest Ekta
-- season (data/ekta/clean/teams.csv);
-- each Ekta team's seasons are compressed into this one record.
CREATE TABLE team (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL,
    circuit_id         INTEGER NOT NULL REFERENCES circuit(id),
    school_id          INTEGER REFERENCES school(id),   -- also its location: city, state, map coordinates
    founded_year       INTEGER,
    gender             TEXT CHECK (gender IN ('all-female', 'all-male', 'mixed')),
    website            TEXT,
    logo               TEXT,          -- image URL
    primary_color      TEXT,
    secondary_color    TEXT,
    spotify            TEXT,
    youtube            TEXT,
    apple_music        TEXT,
    soundcloud         TEXT,
    amazon_music       TEXT,
    email              TEXT,          -- the team's own public contact (Ekta info.contact)
    facebook           TEXT,
    instagram          TEXT,
    twitter            TEXT,
    snapchat           TEXT,
    tiktok             TEXT,
    ekta_org_id        TEXT UNIQUE,
    ekta_first_season  TEXT,          -- first and last seasons the team is in Ekta
    ekta_last_season   TEXT,
    notes              TEXT,
    UNIQUE (name, circuit_id)
);

-- A team in one season, implied by the team appearing in that season's results.
-- (Ekta's per-season team instances are compressed into the team for now.)
CREATE TABLE team_season (
    id                 INTEGER PRIMARY KEY,
    team_id            INTEGER NOT NULL REFERENCES team(id),
    season             TEXT NOT NULL,          -- "2017-18"
    UNIQUE (team_id, season)
);

-- Every spelling of a team name seen in a source, mapped to the team.
CREATE TABLE team_alias (
    alias    TEXT PRIMARY KEY,
    team_id  INTEGER NOT NULL REFERENCES team(id)
);

-- A competition's lasting identity (Ekta: an Organization with competition instances).
CREATE TABLE competition (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE,
    -- 'championship' = a circuit's national championship (e.g. All-American Awaaz).
    -- Team records count competition and championship results separately.
    type         TEXT NOT NULL DEFAULT 'competition' CHECK (type IN ('competition', 'championship')),
    school_id    INTEGER REFERENCES school(id),   -- the university it's held at
    host         TEXT,                            -- the organization that puts it on
    website      TEXT,                            -- data/competitions.csv, else Ekta; so are the contact details below
    logo         TEXT,                            -- image URL; else Ekta's latest season that has one
    email        TEXT,
    facebook     TEXT,
    instagram    TEXT,
    twitter      TEXT,
    snapchat     TEXT,
    tiktok       TEXT,
    ekta_org_id  TEXT UNIQUE,
    notes        TEXT
);

-- A competition can belong to several circuits (Ekta: circuitTypes).
CREATE TABLE competition_circuit (
    competition_id  INTEGER NOT NULL REFERENCES competition(id),
    circuit_id      INTEGER NOT NULL REFERENCES circuit(id),
    PRIMARY KEY (competition_id, circuit_id)
);

-- One edition of a competition (Ekta: a CompetitionInstance).
CREATE TABLE event (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL,          -- "Anahat 2017-18"
    competition_id     INTEGER NOT NULL REFERENCES competition(id),
    season             TEXT,                   -- academic season, "2017-18"
    season_inferred    INTEGER NOT NULL DEFAULT 0,  -- 1 if season was guessed from a bare year
    date               TEXT,                   -- ISO date, when known
    -- Where it was held (both blank for a virtual event): the venue's name ("Herbst Theatre")
    -- and its address ("401 Van Ness Ave, San Francisco, CA 94102", or just the city).
    venue              TEXT,
    address            TEXT,
    venue_id           INTEGER REFERENCES venue(id),   -- the venues.csv row its venue names, if any
    -- This season's school and host, when they aren't the competition's (a competition that
    -- travels, or a one-off move). NULL = the competition's; the event_host view fills them in.
    school_id          INTEGER REFERENCES school(id),
    host               TEXT,
    format             TEXT CHECK (format IN ('in-person', 'virtual', 'hybrid')),  -- NULL = unknown
    status             TEXT NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'cancelled')),
    -- 1 if the event gave none (a showcase, or awards only): known to be none, not missing.
    no_placings        INTEGER NOT NULL DEFAULT 0,
    no_awards          INTEGER NOT NULL DEFAULT 0,
    theme              TEXT,
    livestream         TEXT,                   -- the whole show, live or recorded; performances' timestamps point into it
    playlist           TEXT,                   -- a playlist of the teams' sets
    logo               TEXT,                   -- this season's logo (image URL), from Ekta
    notes              TEXT,
    data_ref           TEXT,
    ekta_oiid          TEXT UNIQUE,
    UNIQUE (competition_id, season)
);

-- Designations given to an event. At most one per manager per event; the
-- composite key guarantees the designation belongs to that manager.
CREATE TABLE event_designation (
    id                  INTEGER PRIMARY KEY,
    event_id            INTEGER NOT NULL REFERENCES event(id),
    circuit_manager_id  INTEGER NOT NULL REFERENCES circuit_manager(id),
    designation_id      INTEGER NOT NULL,
    notes               TEXT,
    data_ref            TEXT,       -- "data/event_designations.csv id 3"
    UNIQUE (event_id, circuit_manager_id),
    FOREIGN KEY (designation_id, circuit_manager_id) REFERENCES designation(id, circuit_manager_id)
);

-- A team's appearance at an event.
CREATE TABLE performance (
    id               INTEGER PRIMARY KEY,   -- its row's id in data/results/performances.csv
    event_id         INTEGER NOT NULL REFERENCES event(id),
    team_id          INTEGER NOT NULL REFERENCES team(id),
    placement        INTEGER,                -- 1, 2, 3 ... NULL = competed, didn't place (or not known)
    placement_label  TEXT,                   -- as displayed: "1st", "3rd (tie)", "Finalist"
    show_order       INTEGER,                -- its slot in the running order: 1 = first on stage. NULL = not known
    title            TEXT,                   -- the set's name or theme, if it had one: "Kahaani"
    video_url        TEXT,                   -- its main video
    timestamp        TEXT,                   -- where the set starts in the event's livestream: "1:02:15"
    livestream_part  TEXT,                   -- for a livestream in parts, the part it's in: "Part 2" (its link's notes)
    livestream_url   TEXT,                   -- the event's livestream (or that part) at that time (a YouTube link starts there)
    set_id           INTEGER REFERENCES team_set(id),  -- what it performed: the team's set that season, if recorded
    notes            TEXT,
    data_ref         TEXT,
    UNIQUE (event_id, team_id)
);

-- Songs, from data/songs.csv: one row per original song, however many teams arrange it.
CREATE TABLE song (
    id          INTEGER PRIMARY KEY,        -- its data/songs.csv id
    title       TEXT NOT NULL,
    from_title  TEXT,                       -- the film or album it's from
    language    TEXT,
    year        INTEGER,
    url         TEXT,                       -- the original, to listen to
    musicbrainz TEXT UNIQUE,                -- its original recording's MusicBrainz id
    notes       TEXT,
    data_ref    TEXT
);

-- Other spellings of a song's title ("Tujhe Dekha Toh" for "Tujhe Dekha To").
CREATE TABLE song_alias (
    song_id  INTEGER NOT NULL REFERENCES song(id),
    alias    TEXT NOT NULL,
    PRIMARY KEY (song_id, alias)
);

-- Singers, bands and composers.
CREATE TABLE artist (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE
);

CREATE TABLE song_artist (
    song_id    INTEGER NOT NULL REFERENCES song(id),
    artist_id  INTEGER NOT NULL REFERENCES artist(id),
    role       TEXT NOT NULL CHECK (role IN ('artist', 'composer')),  -- who performed it, who wrote the music
    position   INTEGER NOT NULL,                                     -- order credited in songs.csv
    PRIMARY KEY (song_id, artist_id, role)
);

-- A team's set in a season: usually one, performed at every competition that season.
-- A team that changed its set has more than one, each with a label.
CREATE TABLE team_set (
    id       INTEGER PRIMARY KEY,
    team_id  INTEGER NOT NULL REFERENCES team(id),
    season   TEXT NOT NULL,
    label    TEXT NOT NULL DEFAULT '',      -- '' for an unlabelled set; else "Spring"
    UNIQUE (team_id, season, label)
);

-- The pieces of a set in order: an arrangement (of one or more songs), or an intro or
-- skit with a title and no songs. From data/results/set_items.csv.
CREATE TABLE set_item (
    id        INTEGER PRIMARY KEY,          -- its set_items.csv id
    set_id    INTEGER NOT NULL REFERENCES team_set(id),
    position  INTEGER,                      -- 1 = first in the set; NULL = not known
    title     TEXT,                         -- a name of its own: a mashup's title, "Intro"
    notes     TEXT,
    data_ref  TEXT,
    UNIQUE (set_id, position)
);

CREATE TABLE set_item_song (
    set_item_id  INTEGER NOT NULL REFERENCES set_item(id),
    position     INTEGER NOT NULL,          -- order in the arrangement
    song_id      INTEGER NOT NULL REFERENCES song(id),
    PRIMARY KEY (set_item_id, position)
);

CREATE TABLE set_item_arranger (
    set_item_id  INTEGER NOT NULL REFERENCES set_item(id),
    person_id    INTEGER NOT NULL REFERENCES person(id),
    PRIMARY KEY (set_item_id, person_id)
);

CREATE TABLE person (
    id     INTEGER PRIMARY KEY,
    name   TEXT NOT NULL UNIQUE,
    notes  TEXT
);

-- Soloists, choreographers, directors, etc. credited on a performance.
CREATE TABLE performance_credit (
    performance_id  INTEGER NOT NULL REFERENCES performance(id),
    person_id       INTEGER NOT NULL REFERENCES person(id),
    role            TEXT NOT NULL,
    PRIMARY KEY (performance_id, person_id, role)
);

-- Judges, emcees, etc. at an event.
CREATE TABLE event_role (
    event_id   INTEGER NOT NULL REFERENCES event(id),
    person_id  INTEGER NOT NULL REFERENCES person(id),
    role       TEXT NOT NULL,
    PRIMARY KEY (event_id, person_id, role)
);

CREATE TABLE award_category (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE,             -- normalized: "Outstanding Arrangement"
    kind  TEXT NOT NULL CHECK (kind IN ('individual', 'team')),
    description  TEXT,
    has_song  INTEGER NOT NULL DEFAULT 0 CHECK (has_song IN (0, 1))  -- 1 = given for a song (a solo, an arrangement): issues.md lists its awards with none
);

-- An award belongs to the winning team's performance at the event; the event,
-- the team and the video are the performance's.
CREATE TABLE award (
    id              INTEGER PRIMARY KEY,    -- its row's id in data/results/awards.csv
    performance_id  INTEGER NOT NULL REFERENCES performance(id),
    category_id     INTEGER NOT NULL REFERENCES award_category(id),
    whole_team      INTEGER NOT NULL DEFAULT 0 CHECK (whole_team IN (0, 1)),  -- 1 = given to the whole team, even if the category is usually individual
    song_title      TEXT,
    set_item_id     INTEGER REFERENCES set_item(id),  -- the piece of the team's set its song is in
    notes           TEXT,
    data_ref        TEXT
);

-- Extra videos and pages for an event, optionally for one team's set:
-- alternate recordings, multi-part uploads, livestreams, event pages.
-- A team's link belongs to its performance (performance_id), so a performance
-- can have any number of videos besides its main video_url.
CREATE TABLE link (
    id              INTEGER PRIMARY KEY,    -- its row's id in data/results/links.csv
    event_id        INTEGER NOT NULL REFERENCES event(id),
    team_id         INTEGER REFERENCES team(id),
    performance_id  INTEGER REFERENCES performance(id),   -- set when team_id is
    kind            TEXT NOT NULL,          -- video, alternate, part, livestream, event page, ...
    url             TEXT NOT NULL,
    notes           TEXT,
    data_ref        TEXT
);

-- Where a fact comes from. role 'primary' is the original source (the video,
-- the results post); 'secondary' is a compilation it was taken from (e.g. the
-- original ASA spreadsheet). locator pinpoints the spot: a timestamp, a page,
-- a spreadsheet cell.
CREATE TABLE citation (
    id         INTEGER PRIMARY KEY,
    entity     TEXT NOT NULL CHECK (entity IN ('event', 'performance', 'award', 'link', 'event_designation', 'set_item')),
    entity_id  INTEGER NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('primary', 'secondary')),
    source_id  INTEGER NOT NULL REFERENCES source(id),
    locator    TEXT,
    -- An event's link for one part of its results (teams_source, lineup_source, placings_source,
    -- awards_source in events.csv): it backs that part for every performance or award there.
    covers     TEXT CHECK (covers IN ('teams', 'lineup', 'placings', 'awards')),
    data_ref   TEXT
);

-- The columns a citation backs, when it names them: "results-post [placement]".
-- A citation with no rows here backs its whole row.
CREATE TABLE citation_field (
    citation_id  INTEGER NOT NULL REFERENCES citation(id),
    field        TEXT NOT NULL,
    PRIMARY KEY (citation_id, field)
);

-- The columns of each cited file that a citation can name (all but id, notes and the
-- source columns), so a whole-row citation can be spread over them.
CREATE TABLE fact_column (
    entity    TEXT NOT NULL,
    field     TEXT NOT NULL,
    position  INTEGER NOT NULL,
    PRIMARY KEY (entity, field)
);

CREATE TABLE award_person (
    award_id   INTEGER NOT NULL REFERENCES award(id),
    person_id  INTEGER NOT NULL REFERENCES person(id),
    PRIMARY KEY (award_id, person_id)
);

-- Problems found while importing, so they can be reviewed and fixed at the source.
CREATE TABLE import_issue (
    id          INTEGER PRIMARY KEY,
    data_ref    TEXT,
    severity    TEXT NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
    kind        TEXT NOT NULL,
    message     TEXT NOT NULL,
    raw         TEXT
);

CREATE INDEX idx_performance_team ON performance(team_id);
CREATE INDEX idx_team_season_team ON team_season(team_id);
CREATE INDEX idx_award_performance ON award(performance_id);
CREATE INDEX idx_link_event ON link(event_id);
CREATE INDEX idx_link_performance ON link(performance_id);
CREATE INDEX idx_citation_entity ON citation(entity, entity_id);
CREATE INDEX idx_award_person_person ON award_person(person_id);

-- ---------------------------------------------------------------- views

CREATE VIEW results AS
SELECT
    c.name               AS competition,
    c.type,
    e.season,
    p.placement,
    p.placement_label,
    t.name               AS team,
    s.short_name         AS school,
    p.video_url,
    (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
       FROM citation ci JOIN source s ON s.id = ci.source_id
      WHERE ci.entity = 'performance' AND ci.entity_id = p.id AND ci.role = 'primary')  AS primary_sources,
    e.id                 AS event_id,
    t.id                 AS team_id
FROM performance p
JOIN event e        ON e.id = p.event_id
JOIN competition c  ON c.id = e.competition_id
JOIN team t         ON t.id = p.team_id
LEFT JOIN school s  ON s.id = t.school_id
WHERE p.placement IS NOT NULL
ORDER BY e.season DESC, c.name, p.placement;

CREATE VIEW award_winners AS
SELECT
    c.name               AS competition,
    c.type,
    e.season,
    ac.name              AS category,
    CASE WHEN a.whole_team THEN '(whole team)' ELSE
    (SELECT group_concat(pe.name, ', ')
       FROM award_person ap JOIN person pe ON pe.id = ap.person_id
      WHERE ap.award_id = a.id) END  AS people,
    t.name               AS team,
    a.song_title,
    p.video_url,                               -- the winning team's performance
    (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
       FROM citation ci JOIN source s ON s.id = ci.source_id
      WHERE ci.entity = 'award' AND ci.entity_id = a.id AND ci.role = 'primary')  AS primary_sources,
    a.notes,
    a.data_ref,
    a.id                 AS award_id,
    a.performance_id,
    a.set_item_id                              -- the piece its song is in (see set_lists)
FROM award a
JOIN performance p     ON p.id = a.performance_id
JOIN event e           ON e.id = p.event_id
JOIN competition c     ON c.id = e.competition_id
JOIN team t            ON t.id = p.team_id
JOIN award_category ac ON ac.id = a.category_id
ORDER BY e.season DESC, c.name, ac.name;

-- Everything that happened at one event: placings first, then the other teams
-- that competed, then awards. more_videos counts a performance's extra videos, its set in the
-- event's livestream included
-- (see performance_videos).
-- Pick a competition and season with the facets (or ?event=...) in Datasette.
CREATE VIEW event_results AS
SELECT * FROM (
    SELECT
        e.name               AS event,
        c.name               AS competition,
        c.type,
        e.season,
        CASE WHEN p.placement IS NULL THEN 'competed' ELSE 'placement' END  AS section,
        coalesce(p.placement_label, 'competed')  AS result,
        p.show_order,
        t.name               AS team,
        p.title,
        NULL                 AS people,
        NULL                 AS song,
        p.video_url,
        nullif((SELECT count(*) FROM link l WHERE l.performance_id = p.id AND l.kind != 'event page')
               + (p.livestream_url IS NOT NULL), 0)  AS more_videos,
        (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
           FROM citation ci JOIN source s ON s.id = ci.source_id
          WHERE ci.entity = 'performance' AND ci.entity_id = p.id AND ci.role = 'primary')  AS primary_sources,
        p.notes,
        p.data_ref,
        p.placement IS NULL  AS section_order,
        p.placement          AS sort_key,
        e.id                 AS event_id
    FROM performance p
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
    JOIN team t        ON t.id = p.team_id
    UNION ALL
    SELECT
        e.name,
        c.name,
        c.type,
        e.season,
        'award',
        ac.name,
        NULL,
        t.name,
        NULL,
        CASE WHEN a.whole_team THEN '(whole team)' ELSE
        (SELECT group_concat(pe.name, ', ')
           FROM award_person ap JOIN person pe ON pe.id = ap.person_id
          WHERE ap.award_id = a.id) END,
        a.song_title,
        p.video_url,
        NULL,
        (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
           FROM citation ci JOIN source s ON s.id = ci.source_id
          WHERE ci.entity = 'award' AND ci.entity_id = a.id AND ci.role = 'primary'),
        a.notes,
        a.data_ref,
        2,
        ac.id,
        e.id
    FROM award a
    JOIN performance p     ON p.id = a.performance_id
    JOIN event e           ON e.id = p.event_id
    JOIN competition c     ON c.id = e.competition_id
    JOIN team t            ON t.id = p.team_id
    JOIN award_category ac ON ac.id = a.category_id
)
ORDER BY season DESC, competition, section_order, sort_key, team;

-- Every event (competition + season) with how much of it is recorded:
-- participations = teams listed in performances.csv, placed or not.
-- Cancelled events are listed too, with status 'cancelled'.
CREATE VIEW event_summary AS
SELECT
    e.name               AS event,
    c.name               AS competition,
    c.type,
    e.season,
    e.date,
    e.status,
    (SELECT count(*) FROM performance p WHERE p.event_id = e.id)  AS participations,
    (SELECT count(*) FROM performance p WHERE p.event_id = e.id AND p.placement IS NOT NULL)  AS placed,
    (SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id
      WHERE p.event_id = e.id)  AS awards,
    e.id                 AS event_id
FROM event e
JOIN competition c ON c.id = e.competition_id
ORDER BY e.season DESC, c.name;

-- Each event's school and host: its own where events.csv gives one, otherwise its
-- competition's. school_from / host_from say which ('event' or 'competition').
CREATE VIEW event_host AS
SELECT
    e.name               AS event,
    c.name               AS competition,
    e.season,
    s.short_name         AS school,
    s.name               AS school_name,
    CASE WHEN e.school_id IS NOT NULL THEN 'event' WHEN c.school_id IS NOT NULL THEN 'competition' END  AS school_from,
    coalesce(e.host, c.host)  AS host,
    CASE WHEN e.host IS NOT NULL THEN 'event' WHEN c.host IS NOT NULL THEN 'competition' END  AS host_from,
    e.id                 AS event_id
FROM event e
JOIN competition c ON c.id = e.competition_id
LEFT JOIN school s ON s.id = coalesce(e.school_id, c.school_id)
ORDER BY e.season DESC, c.name;

-- The logo to show for each event: its own, else the logo of the nearest season of the
-- same competition that has one (the older one when two are as near), else the
-- competition's. logo_season is the season whose logo it is (NULL for the competition's).
CREATE VIEW event_logo AS
WITH ranked AS (    -- each event with every season of its competition that has a logo, nearest first
    SELECT e.id AS event_id, o.id AS logo_event_id,
           row_number() OVER (PARTITION BY e.id ORDER BY
               abs(CAST(substr(o.season, 1, 4) AS INTEGER) - CAST(substr(e.season, 1, 4) AS INTEGER)) IS NULL,
               abs(CAST(substr(o.season, 1, 4) AS INTEGER) - CAST(substr(e.season, 1, 4) AS INTEGER)),
               o.season) AS rank
    FROM event e JOIN event o ON o.competition_id = e.competition_id AND o.logo IS NOT NULL
)
SELECT
    e.name               AS event,
    c.name               AS competition,
    e.season,
    coalesce(n.logo, c.logo)  AS logo,
    n.season             AS logo_season,
    CASE WHEN n.id = e.id THEN 'event' WHEN n.id IS NOT NULL THEN 'nearest season'
         WHEN c.logo IS NOT NULL THEN 'competition' END  AS logo_from,
    e.id                 AS event_id
FROM event e
JOIN competition c ON c.id = e.competition_id
LEFT JOIN ranked r ON r.event_id = e.id AND r.rank = 1
LEFT JOIN event n ON n.id = r.logo_event_id
ORDER BY e.season DESC, c.name;

-- One team's history: every event it competed at (placed or not) and every
-- award, oldest first. Pick the team with the facet (or ?team=...) in Datasette.
CREATE VIEW team_history AS
SELECT * FROM (
    SELECT
        t.name               AS team,
        sc.short_name        AS school,
        e.season,
        e.date,
        c.name               AS competition,
        c.type,
        CASE WHEN p.placement IS NULL THEN 'competed' ELSE 'placement' END  AS section,
        coalesce(p.placement_label, 'competed')  AS result,
        p.show_order,
        p.title,
        NULL                 AS people,
        NULL                 AS song,
        p.video_url,
        nullif((SELECT count(*) FROM link l WHERE l.performance_id = p.id AND l.kind != 'event page')
               + (p.livestream_url IS NOT NULL), 0)  AS more_videos,
        (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
           FROM citation ci JOIN source s ON s.id = ci.source_id
          WHERE ci.entity = 'performance' AND ci.entity_id = p.id AND ci.role = 'primary')  AS primary_sources,
        p.notes,
        p.data_ref,
        p.placement IS NULL  AS section_order,
        p.placement          AS sort_key,
        e.name               AS event,
        e.id                 AS event_id,
        t.id                 AS team_id
    FROM performance p
    JOIN event e        ON e.id = p.event_id
    JOIN competition c  ON c.id = e.competition_id
    JOIN team t         ON t.id = p.team_id
    LEFT JOIN school sc ON sc.id = t.school_id
    UNION ALL
    SELECT
        t.name,
        sc.short_name,
        e.season,
        e.date,
        c.name,
        c.type,
        'award',
        ac.name,
        NULL,
        NULL,
        CASE WHEN a.whole_team THEN '(whole team)' ELSE
        (SELECT group_concat(pe.name, ', ')
           FROM award_person ap JOIN person pe ON pe.id = ap.person_id
          WHERE ap.award_id = a.id) END,
        a.song_title,
        p.video_url,
        NULL,
        (SELECT group_concat(coalesce(s.key, s.url) || coalesce(' ' || ci.locator, ''), '; ')
           FROM citation ci JOIN source s ON s.id = ci.source_id
          WHERE ci.entity = 'award' AND ci.entity_id = a.id AND ci.role = 'primary'),
        a.notes,
        a.data_ref,
        2,
        ac.id,
        e.name,
        e.id,
        t.id
    FROM award a
    JOIN performance p     ON p.id = a.performance_id
    JOIN event e           ON e.id = p.event_id
    JOIN competition c     ON c.id = e.competition_id
    JOIN team t            ON t.id = p.team_id
    JOIN award_category ac ON ac.id = a.category_id
    LEFT JOIN school sc    ON sc.id = t.school_id
)
-- Within a season: by date where known; the championship, which ends the season, last.
ORDER BY team, season, type = 'championship', date, competition, section_order, sort_key;

-- Each team's record. Competition and championship results are counted
-- separately and never added together.
CREATE VIEW team_summary AS
WITH perf AS (
    SELECT p.team_id, p.event_id, p.placement, c.type, e.season
    FROM performance p
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
), aw AS (
    SELECT p.team_id, c.type
    FROM award a
    JOIN performance p ON p.id = a.performance_id
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
)
SELECT
    t.name                                                              AS team,
    s.short_name                                                        AS school,
    count(DISTINCT CASE WHEN p.type = 'competition' THEN p.event_id END)   AS competition_events,  -- competed at, placed or not
    coalesce(sum(p.type = 'competition' AND p.placement = 1), 0)        AS competition_1st,
    coalesce(sum(p.type = 'competition' AND p.placement = 2), 0)        AS competition_2nd,
    coalesce(sum(p.type = 'competition' AND p.placement = 3), 0)        AS competition_3rd,
    (SELECT count(*) FROM aw WHERE aw.team_id = t.id AND aw.type = 'competition')   AS competition_awards,
    count(DISTINCT CASE WHEN p.type = 'championship' THEN p.event_id END)  AS championship_events,
    coalesce(sum(p.type = 'championship' AND p.placement = 1), 0)       AS championship_1st,
    coalesce(sum(p.type = 'championship' AND p.placement = 2), 0)       AS championship_2nd,
    coalesce(sum(p.type = 'championship' AND p.placement = 3), 0)       AS championship_3rd,
    (SELECT count(*) FROM aw WHERE aw.team_id = t.id AND aw.type = 'championship')  AS championship_awards,
    (SELECT season FROM perf WHERE perf.team_id = t.id ORDER BY season LIMIT 1)       AS first_season,
    (SELECT season FROM perf WHERE perf.team_id = t.id ORDER BY season DESC LIMIT 1)  AS last_season,
    t.id                                                                AS team_id
FROM team t
LEFT JOIN school s ON s.id = t.school_id
LEFT JOIN perf p   ON p.team_id = t.id
GROUP BY t.id
ORDER BY championship_1st DESC, championship_2nd DESC, championship_3rd DESC,
         competition_1st DESC, competition_2nd DESC, competition_3rd DESC,
         championship_awards + competition_awards DESC;

-- Every video of every performance: its main video_url first, then the event's livestream
-- at the set's timestamp (kind 'livestream', notes 'at 1:02:15', or 'Part 2 at 1:02:15'), then the links for that
-- team at that event (alternates, parts, ...), in data file order.
CREATE VIEW performance_videos AS
SELECT * FROM (
    SELECT e.name AS event, c.name AS competition, e.season, t.name AS team,
           coalesce(p.placement_label, 'competed') AS result,
           'main' AS kind, p.video_url AS url, NULL AS notes, p.data_ref,
           0 AS link_order, p.id AS performance_id, e.id AS event_id, t.id AS team_id
    FROM performance p
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
    JOIN team t        ON t.id = p.team_id
    WHERE p.video_url IS NOT NULL
    UNION ALL
    -- The set in the event's livestream (or one part of it), at its timestamp.
    SELECT e.name, c.name, e.season, t.name,
           coalesce(p.placement_label, 'competed'),
           'livestream', p.livestream_url, coalesce(p.livestream_part || ' at ', 'at ') || p.timestamp, p.data_ref,
           0, p.id, e.id, t.id
    FROM performance p
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
    JOIN team t        ON t.id = p.team_id
    WHERE p.livestream_url IS NOT NULL
    UNION ALL
    SELECT e.name, c.name, e.season, t.name,
           coalesce(p.placement_label, 'competed'),
           l.kind, l.url, l.notes, l.data_ref,
           l.id, p.id, e.id, t.id
    FROM link l
    JOIN performance p ON p.id = l.performance_id
    JOIN event e       ON e.id = p.event_id
    JOIN competition c ON c.id = e.competition_id
    JOIN team t        ON t.id = p.team_id
    WHERE l.kind != 'event page'
)
ORDER BY season DESC, competition, team, link_order, kind = 'livestream';

-- One row per team and per competition that has a school with coordinates,
-- placed at its school. A competition with no school of its own (one that travels)
-- is placed at the school of its latest event that has one. A championship is placed
-- at the venue of its latest held edition whose venue has coordinates in venues.csv
-- (venue and edition say which), else at its school. datasette-cluster-map draws any
-- table with latitude and longitude columns as a map.
CREATE VIEW map AS
SELECT
    'team'               AS kind,
    t.name               AS name,
    ci.name              AS circuit,
    s.short_name         AS school,
    s.name               AS school_name,
    s.city,
    s.state,
    NULL                 AS venue,
    NULL                 AS edition,
    (SELECT count(DISTINCT p.event_id) FROM performance p WHERE p.team_id = t.id)  AS events_recorded,
    s.latitude,
    s.longitude,
    t.id                 AS team_id,
    NULL                 AS competition_id
FROM team t
JOIN school s   ON s.id = t.school_id
JOIN circuit ci ON ci.id = t.circuit_id
WHERE s.latitude IS NOT NULL AND s.longitude IS NOT NULL
UNION ALL
SELECT
    c.type,
    c.name,
    (SELECT group_concat(ci.name, ', ') FROM competition_circuit cc
       JOIN circuit ci ON ci.id = cc.circuit_id WHERE cc.competition_id = c.id),
    CASE WHEN v.id IS NULL THEN s.short_name END,
    CASE WHEN v.id IS NULL THEN s.name END,
    CASE WHEN v.id IS NULL THEN s.city END,
    CASE WHEN v.id IS NULL THEN s.state END,
    v.name,
    ed.season,
    (SELECT count(*) FROM event e WHERE e.competition_id = c.id AND e.status = 'held'),
    coalesce(v.latitude, s.latitude),
    coalesce(v.longitude, s.longitude),
    NULL,
    c.id
FROM competition c
-- A championship's latest held edition at a venue with coordinates.
LEFT JOIN event ed ON c.type = 'championship' AND ed.id = (
    SELECT e.id FROM event e JOIN venue ve ON ve.id = e.venue_id
     WHERE e.competition_id = c.id AND e.status = 'held' AND ve.latitude IS NOT NULL
     ORDER BY e.season DESC LIMIT 1)
LEFT JOIN venue v ON v.id = ed.venue_id
LEFT JOIN school s ON s.id = coalesce(c.school_id,
    (SELECT e.school_id FROM event e WHERE e.competition_id = c.id AND e.school_id IS NOT NULL
        AND e.status = 'held' ORDER BY e.season DESC LIMIT 1))
WHERE coalesce(v.latitude, s.latitude) IS NOT NULL AND coalesce(v.longitude, s.longitude) IS NOT NULL
ORDER BY kind DESC, name;

-- Every event with its designations, one row per (event, manager).
-- Events with no designation are still listed, with NULL manager columns.
CREATE VIEW event_designations AS
SELECT
    e.name               AS event,
    c.name               AS competition,
    c.type,
    e.season,
    cm.abbreviation      AS circuit_manager,
    d.name               AS designation,
    d.description,
    ed.notes,
    ed.data_ref,
    e.id                 AS event_id,
    cm.id                AS circuit_manager_id,
    d.id                 AS designation_id
FROM event e
JOIN competition c            ON c.id = e.competition_id
LEFT JOIN event_designation ed ON ed.event_id = e.id
LEFT JOIN circuit_manager cm   ON cm.id = ed.circuit_manager_id
LEFT JOIN designation d        ON d.id = ed.designation_id
ORDER BY e.season DESC, e.name, cm.abbreviation;

CREATE VIEW person_awards AS
SELECT
    pe.name              AS person,
    c.name               AS competition,
    c.type,
    e.season,
    ac.name              AS category,
    t.name               AS team,
    a.song_title,
    pe.id                AS person_id
FROM award_person ap
JOIN person pe         ON pe.id = ap.person_id
JOIN award a           ON a.id = ap.award_id
JOIN performance p     ON p.id = a.performance_id
JOIN event e           ON e.id = p.event_id
JOIN competition c     ON c.id = e.competition_id
JOIN award_category ac ON ac.id = a.category_id
JOIN team t            ON t.id = p.team_id
ORDER BY pe.name, e.season;

-- Which teams and competitions are linked to Ekta, unlinked ones first.
CREATE VIEW ekta_links AS
SELECT * FROM (
    SELECT 'team' AS kind, t.name, ci.name AS circuits, t.ekta_org_id,
           (SELECT count(*) FROM performance p WHERE p.team_id = t.id) AS results_recorded,
           t.ekta_first_season || coalesce(' to ' || nullif(t.ekta_last_season, t.ekta_first_season), '') AS ekta_seasons
    FROM team t JOIN circuit ci ON ci.id = t.circuit_id
    UNION ALL
    SELECT 'competition', c.name,
           (SELECT group_concat(ci.name, ', ') FROM competition_circuit cc
              JOIN circuit ci ON ci.id = cc.circuit_id WHERE cc.competition_id = c.id),
           c.ekta_org_id,
           (SELECT count(*) FROM performance p JOIN event e ON e.id = p.event_id WHERE e.competition_id = c.id),
           (SELECT min(e.season) || ' to ' || max(e.season) || ' (' || count(*) || ')'
              FROM event e WHERE e.competition_id = c.id AND e.ekta_oiid IS NOT NULL)
    FROM competition c
)
ORDER BY ekta_org_id IS NOT NULL, kind, name;

-- Every citation, with a readable description of the fact it backs.
CREATE VIEW citations AS
SELECT
    ci.entity,
    CASE ci.entity
        WHEN 'event'       THEN e.name
        WHEN 'performance' THEN pe.name || ': ' || pt.name || coalesce(', ' || p.placement_label, '')
        WHEN 'award'       THEN ae.name || ': ' || ac.name || ' - ' || at.name
        WHEN 'link'        THEN le.name || ': ' || l.kind || coalesce(' - ' || lt.name, '')
        WHEN 'event_designation' THEN de.name || ': ' || d.name
    END                  AS fact,
    ci.role,
    s.key                AS source_key,
    s.type               AS source_type,
    s.title              AS source_title,
    s.url                AS source_url,
    ci.locator,
    ci.data_ref,
    (SELECT group_concat(field, ', ') FROM citation_field cf WHERE cf.citation_id = ci.id)
                         AS fields,
    ci.covers,
    ci.entity_id,
    s.id                 AS source_id,
    ci.id                AS citation_id
FROM citation ci
JOIN source s                ON s.id = ci.source_id
LEFT JOIN event e            ON ci.entity = 'event' AND e.id = ci.entity_id
LEFT JOIN performance p      ON ci.entity = 'performance' AND p.id = ci.entity_id
LEFT JOIN event pe           ON pe.id = p.event_id
LEFT JOIN team pt            ON pt.id = p.team_id
LEFT JOIN award a            ON ci.entity = 'award' AND a.id = ci.entity_id
LEFT JOIN performance ap     ON ap.id = a.performance_id
LEFT JOIN event ae           ON ae.id = ap.event_id
LEFT JOIN award_category ac  ON ac.id = a.category_id
LEFT JOIN team at            ON at.id = ap.team_id
LEFT JOIN link l             ON ci.entity = 'link' AND l.id = ci.entity_id
LEFT JOIN event le           ON le.id = l.event_id
LEFT JOIN team lt            ON lt.id = l.team_id
LEFT JOIN event_designation ed ON ci.entity = 'event_designation' AND ed.id = ci.entity_id
LEFT JOIN event de           ON de.id = ed.event_id
LEFT JOIN designation d      ON d.id = ed.designation_id
ORDER BY ci.entity, ci.entity_id, ci.role;

-- Which sources back each fact: one row per (record, column, citation). A citation that
-- names its columns ("results-post [placement]") backs just those; one that names none
-- backs every column of its row (whole_row = 1). An event's links back their part of the
-- results for every record there (covers): teams_source each performance's competition,
-- season and team; lineup_source its show_order; placings_source its placement;
-- awards_source every column of each award.
CREATE VIEW fact_sources AS
SELECT ci.entity, ci.entity_id, cf.field, ci.role, s.key AS source_key, s.title AS source_title,
       s.url AS source_url, ci.locator, 0 AS whole_row, NULL AS covers, ci.data_ref, s.id AS source_id,
       ci.id AS citation_id
FROM citation ci
JOIN citation_field cf ON cf.citation_id = ci.id
JOIN source s          ON s.id = ci.source_id
UNION ALL
SELECT ci.entity, ci.entity_id, fc.field, ci.role, s.key, s.title, s.url, ci.locator, 1, NULL, ci.data_ref,
       s.id, ci.id
FROM citation ci
JOIN fact_column fc ON fc.entity = ci.entity
JOIN source s       ON s.id = ci.source_id
WHERE ci.covers IS NULL AND NOT EXISTS (SELECT 1 FROM citation_field cf WHERE cf.citation_id = ci.id)
UNION ALL
SELECT 'performance', p.id, m.field, ci.role, s.key, s.title, s.url, ci.locator, 0, ci.covers, ci.data_ref,
       s.id, ci.id
FROM citation ci
-- A line-up lists every team that competed, so it backs who competed as well as the show orders.
JOIN (SELECT 'teams' AS covers, 'competition' AS field UNION ALL SELECT 'teams', 'season'
      UNION ALL SELECT 'teams', 'team' UNION ALL SELECT 'lineup', 'show_order'
      UNION ALL SELECT 'lineup', 'competition' UNION ALL SELECT 'lineup', 'season' UNION ALL SELECT 'lineup', 'team'
      UNION ALL SELECT 'placings', 'placement') m ON m.covers = ci.covers
JOIN performance p ON p.event_id = ci.entity_id
JOIN source s      ON s.id = ci.source_id
WHERE ci.entity = 'event'
UNION ALL
SELECT 'award', a.id, fc.field, ci.role, s.key, s.title, s.url, ci.locator, 0, ci.covers, ci.data_ref,
       s.id, ci.id
FROM citation ci
JOIN performance p  ON p.event_id = ci.entity_id
JOIN award a        ON a.performance_id = p.id
JOIN fact_column fc ON fc.entity = 'award'
JOIN source s       ON s.id = ci.source_id
WHERE ci.entity = 'event' AND ci.covers = 'awards';

-- Every set item with its songs and arrangers, and where the set was performed.
CREATE VIEW set_lists AS
SELECT
    t.name               AS team,
    ts.season,
    ts.label             AS "set",
    si.position,
    si.title,
    (SELECT group_concat(title, '; ') FROM (SELECT s.title FROM set_item_song sis JOIN song s ON s.id = sis.song_id
        WHERE sis.set_item_id = si.id ORDER BY sis.position)) AS songs,
    (SELECT group_concat(pe.name, '; ') FROM set_item_arranger sa JOIN person pe ON pe.id = sa.person_id
        WHERE sa.set_item_id = si.id) AS arrangers,
    (SELECT group_concat(name, '; ') FROM (SELECT e.name FROM performance p JOIN event e ON e.id = p.event_id
        WHERE p.set_id = ts.id ORDER BY e.date, e.name)) AS performed_at,
    (SELECT group_concat(award, '; ') FROM (SELECT ac.name || ' at ' || e.name AS award FROM award a
        JOIN award_category ac ON ac.id = a.category_id JOIN performance p ON p.id = a.performance_id
        JOIN event e ON e.id = p.event_id WHERE a.set_item_id = si.id ORDER BY e.date, e.name, ac.id)) AS awards,
    si.notes,
    si.id                AS set_item_id,
    ts.id                AS set_id,
    t.id                 AS team_id
FROM set_item si
JOIN team_set ts ON ts.id = si.set_id
JOIN team t      ON t.id = ts.team_id
ORDER BY ts.season DESC, t.name, ts.label, si.position IS NULL, si.position, si.id;

-- One row per song in a set item: every arrangement of every song.
CREATE VIEW song_arrangements AS
SELECT
    s.title              AS song,
    (SELECT group_concat(name, '; ') FROM (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id
        WHERE sa.song_id = s.id AND sa.role = 'artist' ORDER BY sa.position)) AS artists,
    (SELECT group_concat(name, '; ') FROM (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id
        WHERE sa.song_id = s.id AND sa.role = 'composer' ORDER BY sa.position)) AS composers,
    s.from_title,
    t.name               AS team,
    ts.season,
    si.title             AS set_item,
    (SELECT count(*) FROM set_item_song o WHERE o.set_item_id = si.id) AS songs_in_item,
    s.id                 AS song_id,
    si.id                AS set_item_id,
    t.id                 AS team_id
FROM set_item_song sis
JOIN song s      ON s.id = sis.song_id
JOIN set_item si ON si.id = sis.set_item_id
JOIN team_set ts ON ts.id = si.set_id
JOIN team t      ON t.id = ts.team_id
ORDER BY s.title, ts.season, t.name;
