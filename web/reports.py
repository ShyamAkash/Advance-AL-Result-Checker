"""Superadmin reports on saved student records. No credentials or session data."""
from uuid import UUID

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from web import csv_results, streams, history
from web.blobs import XLSX_TYPE

PAGE_SIZE = 50


def staff_name(value):
    value = ' '.join(value.split())
    if not value or len(value) > 100 or '\x00' in value:
        raise ValueError('Enter a staff member name.')
    return value


class Staff(BaseModel):
    name: str
    validate_name = field_validator('name')(staff_name)


COLUMNS = {
    'file': 'lower(filename)', 'year': 'exam_year', 'staff': 'lower(staff)',
    'status': 'status', 'updated': 'updated_at', 'stream': 'stream',
    'district': 'district', 'grade': 'grade', 'island': 'island',
    'rank': 'district_rank', 'z': 'z', 'name': "lower(data->>'Student Name')",
    'nic': "data->>'NIC'", 'index': "data->>'Index Number'",
    'subject1': "data->>'Subject 1'", 'subject2': "data->>'Subject 2'",
    'mark1': "data->>'Mark 1'", 'mark2': "data->>'Mark 2'",
}


class Filters(BaseModel):
    model_config = ConfigDict(extra='forbid', str_max_length=256, str_strip_whitespace=True)
    files: list[UUID] = Field(default_factory=list, max_length=5000)
    staff: str = ''
    year: str = ''
    district: str = ''
    stream: str = ''
    grade: str = ''
    status: str = ''
    search: str = ''
    island_below: int | None = Field(None, ge=1, le=10000000)
    district_below: int | None = Field(None, ge=1, le=10000000)
    sort: str = 'updated'
    descending: bool = True
    page: int = Field(1, ge=1, le=1000000)

    @field_validator('sort')
    @classmethod
    def validate_sort(cls, value):
        if value not in COLUMNS:
            raise ValueError('Unknown sort column.')
        return value

    @field_validator('*')
    @classmethod
    def check_text(cls, value):
        if isinstance(value, str) and '\x00' in value:
            raise ValueError('Invalid filter.')
        return value


# One record per file and NIC. Aggregate staff before joining to avoid
# multiplying grades and rank counts for files with several contributors.
STAFF = """SELECT file_id, array_agg(name ORDER BY lower(name)) AS names
           FROM result_file_staff GROUP BY file_id"""
BASE = f"""
WITH records AS (
    SELECT i.id,i.file_id,i.reused_from,i.position,i.status,i.updated_at,i.data,i.note,
           f.name AS filename,f.exam_year,array_to_string(s.names,', ') AS staff,
           nullif(i.data->>'District','') AS district,
           nullif(i.data->>'Subject Stream','') AS stream,
           coalesce(nullif(upper(i.data->>'ICT Grade'),''),
                    CASE WHEN 'No ICT'=ANY(string_to_array(i.data->>'Result Note',' | '))
                         THEN 'No ICT' END) AS grade,
           CASE WHEN i.data->>'Island Rank' ~ '^[0-9]{{1,10}}$'
                THEN (i.data->>'Island Rank')::bigint END AS island,
           CASE WHEN i.data->>'District Rank' ~ '^[0-9]{{1,10}}$'
                THEN (i.data->>'District Rank')::bigint END AS district_rank,
           CASE WHEN i.data->>'Z-Score' ~ '^-?[0-9]{{1,4}}([.][0-9]{{1,15}})?$'
                THEN (i.data->>'Z-Score')::numeric END AS z
    FROM result_items i JOIN result_files f ON f.id=i.file_id
    LEFT JOIN ({STAFF}) s ON s.file_id=i.file_id WHERE f.deleted_at IS NULL
)
"""


def options(store):
    with store.transaction(snapshot=True) as conn:
        files = conn.execute(f"""SELECT f.id,f.name,f.exam_year,f.created_at,s.names
            FROM result_files f LEFT JOIN ({STAFF}) s ON s.file_id=f.id WHERE f.deleted_at IS NULL
            ORDER BY f.created_at DESC,f.id""").fetchall()
        choices = conn.execute(BASE + """SELECT array_agg(DISTINCT stream ORDER BY stream) AS stream,
            array_agg(DISTINCT district ORDER BY district) AS district,
            array_agg(DISTINCT grade ORDER BY grade) AS grade FROM records""").fetchone()
    return {'files': files, 'choices': choices}


def query(filters):
    where, args = [], []
    for field, column in [('year','exam_year'), ('district','district'), ('stream','stream'),
                          ('grade','grade'), ('status','status')]:
        value = getattr(filters, field)
        if value:
            where.append(column + '=%s')
            args.append(value)
    if filters.files:
        where.append('file_id=ANY(%s::uuid[])')
        args.append(filters.files)
    if filters.staff:
        where.append('file_id IN (SELECT file_id FROM result_file_staff WHERE lower(name)=lower(%s))')
        args.append(filters.staff)
    if filters.search:
        where.append("""strpos(lower(concat_ws(' ',filename,staff,data->>'NIC',data->>'Student Name',
            data->>'Index Number',district,stream,data->>'Subject 1',data->>'Subject 2',
            data->>'Result Note',note)),lower(%s))>0""")
        args.append(filters.search)
    for col, threshold in [('island',filters.island_below),('district_rank',filters.district_below)]:
        if threshold is not None:
            where.append(col+' BETWEEN 1 AND %s')
            args.append(threshold-1)
    clause = ' AND '.join(where) or 'TRUE'
    direction = 'DESC' if filters.descending else 'ASC'
    order = f' ORDER BY {COLUMNS[filters.sort]} {direction} NULLS LAST, file_id, position, id'
    return BASE + ', filtered AS (SELECT * FROM records WHERE '+clause+') ', args, order


SUMMARY = """
SELECT count(*) AS total,count(DISTINCT file_id) AS files,
    count(DISTINCT nullif(data->>'NIC','')) FILTER (WHERE status<>'invalid') AS unique_ids,
    count(*) FILTER (WHERE status='complete') AS complete,
    count(*) FILTER (WHERE status='invalid') AS invalid,
    count(*) FILTER (WHERE status='partial') AS partial,
    count(*) FILTER (WHERE status='pending') AS pending,
    count(*) FILTER (WHERE status='error') AS errors,
    count(*) FILTER (WHERE status<>'invalid' AND island BETWEEN 1 AND 19) AS island_top,
    count(*) FILTER (WHERE status<>'invalid' AND district_rank BETWEEN 1 AND 9) AS district_top,
    min(island) FILTER (WHERE status<>'invalid' AND island>0) AS best_island,
    min(district_rank) FILTER (WHERE status<>'invalid' AND district_rank>0) AS best_district,
    round(avg(z) FILTER (WHERE status<>'invalid'),4) AS average_z,
    max(z) FILTER (WHERE status<>'invalid') AS highest_z,
    min(z) FILTER (WHERE status<>'invalid') AS lowest_z,
    count(*) FILTER (WHERE status<>'invalid' AND grade IN ('A','B','C','S')) AS passes,
    count(*) FILTER (WHERE status<>'invalid' AND grade IN ('A','B','C','S','W')) AS graded
FROM filtered"""
GROUPS = """SELECT CASE WHEN grouping(grade)=0 THEN 'grade'
                          WHEN grouping(stream)=0 THEN 'stream'
                          ELSE 'district' END AS category,
                   coalesce(grade,stream,district,'Unknown') AS label, count(*) AS n
            FROM filtered WHERE status<>'invalid'
            GROUP BY GROUPING SETS ((grade),(stream),(district))
            ORDER BY category,n DESC,label"""
ROWS = """SELECT file_id,reused_from,filename,exam_year,staff,status,updated_at,note,
          data - '_defaults' - '_csv_district' AS data FROM filtered"""


def search(store, filters):
    sql, args, order = query(filters)
    with store.transaction(snapshot=True) as conn:
        stats = conn.execute(sql + SUMMARY, args).fetchone()
        groups = conn.execute(sql + GROUPS, args).fetchall()
        rows = conn.execute(sql + ROWS + order + ' LIMIT %s OFFSET %s',
                            [*args, PAGE_SIZE, (filters.page-1)*PAGE_SIZE]).fetchall()
    return {'stats': stats, 'groups': groups, 'rows': rows, 'page_size': PAGE_SIZE}


def export(store, filters):
    sql, args, order = query(filters)
    with store.transaction(snapshot=True) as conn:
        if filters.files:
            found = conn.execute('SELECT count(*) AS n FROM result_files WHERE deleted_at IS NULL AND id=ANY(%s::uuid[])',
                                 (filters.files,)).fetchone()
            if found['n'] != len(set(filters.files)):
                raise HTTPException(409, 'A selected file was deleted. Refresh the list.')
        rows = conn.execute(sql + ROWS + order, args).fetchall()
    if not rows:
        raise HTTPException(404, 'No records match these filters.')
    records = []
    for row in rows:
        data = row['data']
        if row['status'] == 'invalid':
            data['_invalid'] = True
        elif row['note']:
            data['Result Note'] = streams.append_note(data.get('Result Note',''), row['note'])
        records.append(data)
    content = csv_results.render(records, report=True)
    history.audit(store,'Export',[row['file_id'] for row in rows],str(len(rows))+' records in export')
    return StreamingResponse((content[i:i+65536] for i in range(0,len(content),65536)),
                             media_type=XLSX_TYPE,
                             headers={'Content-Disposition':'attachment; filename="AL-results.xlsx"'})


class Comparison(BaseModel):
    start: int = Field(ge=1900,le=9998)
    end: int = Field(ge=1901,le=9999)
    direction: str = Field(default='',pattern='^(|Improved|Declined|Unchanged|Conflict|Missing)$')
    search: str = Field(default='',max_length=160)
    page: int = Field(1,ge=1)


def comparison(store, options, download=False):
    from collections import Counter,defaultdict
    if options.end-options.start not in (1,2):
        raise HTTPException(422,'Select two or three consecutive exam years.')
    years=list(map(str,range(options.start,options.end+1)))
    with store.transaction(snapshot=True) as conn:
        records=conn.execute("""SELECT i.nic,i.data->>'Student Name' AS name,
            upper(i.data->>'ICT Grade') AS grade,f.exam_year,f.id,f.name AS filename
            FROM result_items i JOIN result_files f ON f.id=i.file_id
            WHERE f.deleted_at IS NULL AND i.status<>'invalid' AND f.exam_year=ANY(%s::text[])
            ORDER BY i.nic,f.exam_year,f.created_at,f.id""",(years,)).fetchall()
    students=defaultdict(list)
    for row in records:
        students[row['nic']].append(row)
    levels=['W','S','C','B','A']
    results=[]
    counts=Counter()
    sources=set()
    term=options.search.strip().casefold()
    for nic,rows in students.items():
        if len({r['exam_year'] for r in rows})<2:
            continue
        if term and term not in nic.casefold() and not any(term in (r['name'] or '').casefold() for r in rows):
            continue
        names=[r['name'] for r in rows if r['name']]
        grades=[]
        for year in years:
            marks={r['grade'] for r in rows if r['exam_year']==year and r['grade'] in levels}
            grades.append('Conflict' if len(marks)>1 else next(iter(marks),''))
        def change(a,b):
            return levels.index(b)-levels.index(a) if a in levels and b in levels else None
        steps=[change(a,b) for a,b in zip(grades,grades[1:])]
        net=change(grades[0],grades[-1])
        if 'Conflict' in grades:
            direction='Conflict'
            net=None
        elif net is None:
            direction='Missing'
        else:
            direction='Improved' if net>0 else 'Declined' if net<0 else 'Unchanged'
        counts[direction]+=1
        if options.direction and direction!=options.direction:
            continue
        sources.update(r['id'] for r in rows)
        results.append([nic,names[-1] if names else '',*grades,*steps,net,direction,
                        ' | '.join(r['exam_year']+' '+r['filename'] for r in rows)])
    headings=['NIC','Student',*years,*[a+' to '+b for a,b in zip(years,years[1:])],
              'Net steps','Change','Source files']
    results.sort(key=lambda row:(row[-3] is None,-abs(row[-3] or 0),row[0]))
    if download:
        from io import BytesIO
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        if not results:
            raise HTTPException(404,'No matching students.')
        book=Workbook(write_only=True)
        sheet=book.create_sheet('ICT comparison')
        sheet.freeze_panes='C2'
        sheet.append(headings)
        for row in results:
            cells=[]
            for value in row:
                cell=WriteOnlyCell(sheet,value=value)
                if isinstance(value,str):
                    cell.data_type='s'
                cells.append(cell)
            sheet.append(cells)
        output=BytesIO()
        book.save(output)
        output.seek(0)
        history.audit(store,'ICT comparison export',sources,' to '.join([years[0],years[-1]]))
        return StreamingResponse(output,media_type=XLSX_TYPE,
            headers={'Content-Disposition':'attachment; filename="ICT-comparison.xlsx"'})
    start=(options.page-1)*PAGE_SIZE
    return {'headers':headings,'counts':counts,'total':len(results),
            'rows':results[start:start+PAGE_SIZE],'page_size':PAGE_SIZE}


def activity(store, section, page, search):
    queries={
        'bin':"""SELECT f.id,f.name,f.exam_year,f.deleted_at,
            count(i.id) AS records FROM result_files f JOIN result_items i ON i.file_id=f.id
            WHERE f.deleted_at IS NOT NULL AND strpos(lower(f.name),lower(%s))>0
            GROUP BY f.id ORDER BY f.deleted_at DESC,f.id""",
        'audit':"""SELECT id,occurred_at,actor,action,filename,file_id,detail FROM result_audit
            WHERE strpos(lower(concat_ws(' ',actor,action,filename,file_id,detail)),lower(%s))>0
            ORDER BY id DESC""",
        'duplicates':"""SELECT nic,exam_year,count(*) AS files,
            string_agg(filename,', ' ORDER BY filename) AS names,
            string_agg(DISTINCT grade,', ' ORDER BY grade) AS grades,
            count(reused_from) AS reused FROM (
                SELECT i.nic,f.exam_year,f.name AS filename,i.reused_from,
                       nullif(upper(i.data->>'ICT Grade'),'') AS grade,
                       i.data->>'Student Name' AS student
                FROM result_files f JOIN result_items i ON i.file_id=f.id
                WHERE f.deleted_at IS NULL AND i.status<>'invalid') saved
            GROUP BY nic,exam_year HAVING count(*)>1 AND
            bool_or(strpos(lower(concat_ws(' ',nic,filename,student,exam_year)),lower(%s))>0)
            ORDER BY files DESC,exam_year DESC,nic"""
    }
    with store.transaction(snapshot=True) as conn:
        rows=conn.execute(queries[section]+' LIMIT %s OFFSET %s',
                          (search,PAGE_SIZE+1,(page-1)*PAGE_SIZE)).fetchall()
    return {'rows':rows[:PAGE_SIZE],'more':len(rows)>PAGE_SIZE}
