"""Interval forcing and reproducible rainfall-event statistics for monsoon runs."""
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite
import csv


def utc_time(value):
    value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError('Forcing interval timestamps must be explicit UTC')
    return value


@dataclass(frozen=True)
class Interval:
    start: float
    end: float
    rain_mm_h: float = 0.
    inlet_m3_s: float = 0.
    inlet_end_m3_s: float | None = None
    potential_evap_mm_day: float = 4.
    tailwater_sw_m: float | None = None
    tailwater_se_m: float | None = None

    def inflow(self, t):
        if self.inlet_end_m3_s is None:
            return self.inlet_m3_s
        fraction = (t-self.start)/(self.end-self.start)
        return self.inlet_m3_s + fraction*(self.inlet_end_m3_s-self.inlet_m3_s)


class Forcing:
    def __init__(self, start_utc, intervals):
        self.start_utc = utc_time(start_utc)
        self.intervals = tuple(intervals)
        cursor = 0.
        for block in self.intervals:
            if block.start != cursor or not isfinite(block.end) or block.end <= cursor:
                raise ValueError('Forcing must start at zero and have contiguous, ordered intervals')
            for name in ('rain_mm_h', 'inlet_m3_s', 'inlet_end_m3_s', 'potential_evap_mm_day'):
                value = getattr(block, name)
                if value is not None and (not isfinite(value) or value < 0):
                    raise ValueError(f'Invalid forcing value for {name}')
            for stage in (block.tailwater_sw_m, block.tailwater_se_m):
                if stage is not None and not isfinite(stage):
                    raise ValueError('Boundary stages must be finite metres on the model datum')
            cursor = block.end
        if not self.intervals:
            raise ValueError('Forcing is empty')
        self.ends = tuple(block.end for block in self.intervals)
        self.duration = self.ends[-1]

    def at(self, t):
        if not 0 <= t < self.duration:
            raise ValueError('Time is outside the forcing')
        return self.intervals[bisect_right(self.ends, t)]

    @property
    def rain_total_mm(self):
        return sum(b.rain_mm_h*(b.end-b.start)/3600 for b in self.intervals)

    @classmethod
    def read(cls, path):
        with path.open(newline='') as stream:
            rows = list(csv.DictReader(stream))
        if not rows:
            raise ValueError('Forcing CSV has no intervals')
        start = utc_time(rows[0]['start_utc'])
        intervals = []
        for row in rows:
            sec = lambda key: (utc_time(row[key])-start).total_seconds()
            optional = lambda key: float(row[key]) if row.get(key) else None
            intervals.append(Interval(sec('start_utc'), sec('end_utc'), float(row['rain_mm_h']),
                                      float(row['inlet_m3_s']), optional('inlet_end_m3_s'),
                                      float(row['potential_evap_mm_day']),
                                      optional('tailwater_sw_m'), optional('tailwater_se_m')))
        return cls(start.isoformat(), intervals)

    def write(self, path):
        names = ('start_utc', 'end_utc', 'rain_mm_h', 'inlet_m3_s', 'inlet_end_m3_s',
                 'potential_evap_mm_day', 'tailwater_sw_m', 'tailwater_se_m')
        stamp = lambda seconds: (self.start_utc+timedelta(seconds=seconds)).isoformat()
        with path.open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(names)
            for block in self.intervals:
                writer.writerow((stamp(block.start), stamp(block.end),
                                 *(getattr(block, key) for key in names[2:])))


def controlled_forcing(hours):
    """Common rain depth and boundary conditions, with an equal recession window."""
    if hours not in (1, 24):
        raise ValueError('Controlled event duration must be 1 h or 24 h')
    storm = hours*3600
    return Forcing('2000-01-01T00:00:00Z', [Interval(0, storm, 60/hours),
                                            Interval(storm, storm+72*3600)])


def legacy_forcing(config, scenario):
    """Reproduce the preliminary storm and its continuous triangular inflow."""
    storm = 3600*config['storm_duration_h']
    end = storm+3600*config['recession_duration_h']
    rain, q = scenario['rain_mm_hr'], scenario['inlet_peak_m3_s']
    e = config['evaporation_mm_day']
    return Forcing('2000-01-01T00:00:00Z', [
        Interval(0, storm/2, rain, 0, q, e),
        Interval(storm/2, storm, rain, q, 0, e),
        Interval(storm, end, potential_evap_mm_day=e),
    ])


def rain_events(depths, step_minutes, gap_hours, measurable_mm=.1):
    """Index-based event depths from a complete regular time series."""
    step_h = step_minutes/60
    gap_slots = round(gap_hours/step_h)
    if step_minutes not in (15, 30, 60) or gap_slots < 1:
        raise ValueError('Event catalogue requires regular subdaily data and a positive dry gap')
    hourly = round(1/step_h)
    if any(not isfinite(x) or x < 0 for x in depths):
        raise ValueError('Incomplete or invalid rainfall series')
    wet = [i for i,x in enumerate(depths) if x >= measurable_mm]
    if not wet:
        return []
    starts = [wet[0]]
    stops = []
    for left,right in zip(wet,wet[1:]):
        if right-left-1 >= gap_slots:
            stops.append(left+1)
            starts.append(right)
    stops.append(wet[-1]+1)
    events = []
    for start,stop in zip(starts,stops):
        segment = depths[start:stop]
        total = sum(segment)
        if total < 1.:
            continue
        antecedent = [sum(depths[max(0,start-round(d*24/step_h)):start])
                      if start >= round(d*24/step_h) else None for d in (7,14,30)]
        events.append({'start_index':start, 'end_index_exclusive':stop, 'duration_h':(stop-start)*step_h,
                       'depth_mm':total, 'peak_interval_mm_h':max(segment)/step_h,
                       'peak_1h_mm':max(sum(segment[i:i+hourly]) for i in range(len(segment))),
                       **{f'antecedent_{d}d_mm':v for d,v in zip((7,14,30),antecedent)}})
    for i,event in enumerate(events):
        event['gap_from_previous_event_h'] = (
            (event['start_index']-events[i-1]['end_index_exclusive'])*step_h if i else None)
    return events
