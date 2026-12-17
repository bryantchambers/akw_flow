"""Surface-water mass balance and tagged storm water diagnostics for the Angkor screen."""
import math
import time

import numpy as np
from numba import cuda

from . import native_gpu as native

# Column order is used by the output writer and water-budget checks.
TOTALS = ('evaporation', 'infiltration', 'southwest_outfall', 'southeast_outfall',
          'pulse_evaporation', 'pulse_infiltration', 'pulse_southwest_outfall',
          'pulse_southeast_outfall', 'wet_hours', 'slow_wet_hours', 'shallow_slow_hours',
          'pulse_exposure_hours', 'pulse_peak_depth', 'pulse_arrival_hour', 'peak_depth',
          'recession_wet_hours')


@cuda.jit(cache=True)
def advance_local(depth, tag, qx, qy, inlet, sinks, outlet_width, metrics,
                  cols, dx, dt, now, source_depth, tagged, storm_seconds,
                  evap_rate, outfall_coef, wet_depth, slow_speed, shallow_depth):
    i = cuda.grid(1)
    if i >= depth.size or sinks[i] < 0:
        return
    h = depth[i]
    m = tag[i]
    if inlet[i]:
        h += source_depth
        if tagged:
            m += source_depth
    # Infiltration and evaporation share the available water proportionally
    # when the surface dries in less than a timestep.
    evaporation = evap_rate * dt
    infiltration = sinks[i] * dt
    total_loss = evaporation + infiltration
    if total_loss > h:
        factor = h / total_loss
        evaporation *= factor
        infiltration *= factor
    outlet = outlet_width[i]
    fraction = m / h if h > 0 else 0.0
    rem = max(0.0, h - evaporation - infiltration)
    out = min(rem, outfall_coef * abs(outlet) * rem ** 1.5 * dt / (dx * dx))
    h = rem - out
    m = max(0.0, m - fraction * (evaporation + infiltration + out))
    depth[i] = h
    tag[i] = m
    metrics[0, i] += evaporation
    metrics[1, i] += infiltration
    metrics[4, i] += evaporation * fraction
    metrics[5, i] += infiltration * fraction
    if outlet < 0:
        metrics[2, i] += out
        metrics[6, i] += out * fraction
    elif outlet > 0:
        metrics[3, i] += out
        metrics[7, i] += out * fraction
    if h >= wet_depth:
        dt_hours = dt / 3600.
        metrics[8, i] += dt_hours
        if now >= storm_seconds:
            metrics[15, i] += dt_hours
        largest_face_flux = max(abs(qx[i]), abs(qy[i]))
        if i % cols:
            largest_face_flux = max(largest_face_flux, abs(qx[i - 1]))
        if i >= cols:
            largest_face_flux = max(largest_face_flux, abs(qy[i - cols]))
        if largest_face_flux / h <= slow_speed:
            metrics[9, i] += dt_hours
            if h <= shallow_depth:
                metrics[10, i] += dt_hours
        if m > 0.0:
            metrics[11, i] += dt_hours * m / h
    metrics[12, i] = max(metrics[12, i], m)
    if m >= 0.0001 and metrics[13, i] < 0:
        metrics[13, i] = (now + dt) / 3600.
    metrics[14, i] = max(metrics[14, i], h)


def simulate(domain, config, scenario, snapshot):
    """Run the established local-inertial CUDA solver with explicit surface losses."""
    if not cuda.is_available():
        raise RuntimeError('This screen requires a CUDA device. Submit its Slurm job.')
    dx = config['spacing_m']
    area = dx * dx
    z = domain['terrain'].astype('float32')
    shape = z.shape
    valid = np.isfinite(z)
    wet = domain['mapped_water']
    initial = domain['initial_depth'].astype('float64')
    inlet = domain['inlet'].astype('uint8')
    width = domain['outlet_width'].astype('float32')
    num_sources = int(inlet.sum())
    if not num_sources or not np.any(width < 0) or not np.any(width > 0):
        raise ValueError('Run needs a mapped inlet and both downstream model boundary groups')

    def device(field):
        return cuda.to_device(np.ascontiguousarray(field).reshape(-1))

    zeros = np.zeros_like(initial)
    loss = np.where(valid, np.where(wet, config['mapped_water_seepage_mm_hr'],
                                    config['land_infiltration_mm_hr']) / 3.6e6, -1.0)
    d_z, h, tag = device(z), device(initial), device(zeros)
    next_h, next_tag = device(zeros), device(zeros)
    qx, qy, scale = device(zeros), device(zeros), device(zeros)
    d_inlet, sinks, outlets = device(inlet), device(loss), device(width)
    metrics = np.zeros((len(TOTALS), z.size), dtype='float64')
    metrics[13].fill(-1)
    metrics[14] = initial.ravel()
    diagnostic = cuda.to_device(metrics)
    blocks = (z.size + native.TPB - 1) // native.TPB
    stats = [cuda.device_array((7, blocks), np.float64)]
    while stats[-1].shape[1] > 1:
        stats.append(cuda.device_array((7, (stats[-1].shape[1] + native.TPB - 1) // native.TPB),
                                       np.float64))
    storm = 3600 * config['storm_duration_h']
    end = storm + 3600 * config['recession_duration_h']
    pulse_start, pulse_stop = (60 * v for v in config['pulse_window_min'])
    event_times = set(np.arange(0, min(end, 3 * storm)+1,
                                60 * config['snapshot_early_minutes']).tolist())
    event_times.update(np.arange(3 * storm, end+1, 60 * config['snapshot_late_minutes']).tolist())
    event_times.update([0, storm, pulse_start, pulse_stop, end])
    event_times = sorted(t for t in event_times if 0 <= t <= end)
    rain_total = inflow_total = tag_total = 0.0
    start = time.monotonic()
    t, steps = 0.0, 0
    max_depth = max(float(initial.max()), 0.01)
    domain_area = float(valid.sum() * area)

    def record():
        depth = h.copy_to_host().reshape(shape)
        pulse = tag.copy_to_host().reshape(shape)
        snapshot(t, depth, pulse, rain_total, inflow_total, tag_total)

    record()
    for stop in event_times[1:]:
        while stop - t > 1e-8:
            dt = min(stop-t, config['max_step_s'],
                     config['cfl'] * dx / math.sqrt(9.80665 * max_depth))
            mid = t + 0.5 * dt
            if mid < storm:
                rain = scenario['rain_mm_hr'] / 3.6e6
                normalized_time = mid / storm
                q = scenario['inlet_peak_m3_s'] * (1.0 - abs(2.0 * normalized_time - 1.0))
            else:
                q = rain = 0.0
            tag_inflow = pulse_start <= mid < pulse_stop
            rain_total += rain * dt * domain_area
            inflow_total += q * dt
            if tag_inflow:
                tag_total += q * dt
            native.momentum[blocks, native.TPB](d_z, h, qx, qy, shape[1], dt, dx,
                                                config['manning_n'], 1e-6)
            native.donor_scales[blocks, native.TPB](h, qx, qy, scale, shape[1], dt, dx)
            native.limit_faces[blocks, native.TPB](qx, qy, scale, shape[1])
            native.update[blocks, native.TPB](d_z, h, tag, qx, qy, next_h, next_tag, shape[1],
                                             dt, dx, rain, 0.0, stats[0])
            advance_local[blocks, native.TPB](
                next_h, next_tag, qx, qy, d_inlet, sinks, outlets, diagnostic,
                shape[1], dx, dt, t, q * dt / (num_sources * area), tag_inflow, storm,
                config['evaporation_mm_day'] / 86400000., config['outfall_coefficient'],
                config['wet_depth_m'], config['slow_velocity_m_s'], config['shallow_depth_m'],
            )
            for source, target in zip(stats, stats[1:]):
                native.reduce_diagnostics[target.shape[1], native.TPB](source, target)
            current = stats[-1].copy_to_host()[:, 0]
            max_depth = max(0.01, float(current[4]) + q * dt / (num_sources * area))
            if not np.isfinite(current).all():
                raise RuntimeError('Nonfinite solver state')
            h, next_h = next_h, h
            tag, next_tag = next_tag, tag
            t += dt
            steps += 1
        t = stop
        record()
        print(f"{scenario['id']}  {t/3600:.2f} h / {end/3600:.2f} h  {steps:,} steps  {time.monotonic()-start:.0f} s",
              flush=True)
    fields = diagnostic.copy_to_host().reshape((len(TOTALS), *shape))
    depth = h.copy_to_host().reshape(shape)
    pulse = tag.copy_to_host().reshape(shape)
    water = dict(initial=float(initial.sum()*area), rain=rain_total, inlet=inflow_total,
                 final=float(depth.sum()*area))
    tagged_water = dict(inlet=tag_total, final=float(pulse.sum()*area))
    for k in TOTALS[:4]:
        water[k] = float(fields[TOTALS.index(k)].sum()*area)
        tagged_water[k] = float(fields[TOTALS.index('pulse_'+k)].sum()*area)
    water['residual'] = (water['initial'] + water['rain'] + water['inlet']
                         - sum(water[k] for k in ('final', *TOTALS[:4])))
    tagged_water['residual'] = tagged_water['inlet'] - sum(tagged_water[k] for k in ('final', *TOTALS[:4]))
    for b in (water, tagged_water):
        if abs(b['residual']) > max(1e-6, b['inlet'] * 1e-6):
            raise RuntimeError(f'Water budget did not close: {b}')
    device_info = cuda.get_current_device().name
    return depth, pulse, fields, {
        'water_m3': water, 'tagged_water_m3': tagged_water, 'steps': steps,
        'wall_s': time.monotonic()-start,
        'device': device_info.decode() if isinstance(device_info, bytes) else str(device_info),
    }
