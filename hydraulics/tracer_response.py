"""Recover interval tracer flux/concentration without normalizing away losses.

Oriented gauge crossings may count recirculating material repeatedly. Only the
experiment's absorbing crop-boundary export is first-exit recovery. A finite
input pulse under changing hydraulics is not a stationary impulse-response RTD.
"""
import numpy as np


def interval_response(routing):
    records=routing['records'];times=np.asarray([r['time_s'] for r in records],float)
    if len(times)<2 or not np.isfinite(times).all() or np.any(np.diff(times)<=0):
        raise ValueError('Strictly increasing observation times required')
    dt=np.diff(times);injected=np.asarray([r['injected_mass_kg'] for r in records],float)
    if not np.isfinite(injected).all() or np.any(np.diff(injected)<0) or injected[-1]<=0:
        raise ValueError('A finite positive injected mass is required')
    gauge=np.asarray([r['gauge_cumulative'] for r in records],float)
    boundary=np.asarray([r['boundary_cumulative'] for r in records],float)
    for values in (gauge,boundary):
        if values.ndim!=3 or values.shape[0]!=len(times) or values.shape[2]!=4 or not np.isfinite(values).all():
            raise ValueError('Expected cumulative positive/negative water and tracer transfers')
        if np.any(np.diff(values,axis=0)<0):raise ValueError('Gross cumulative transfers must not decrease')
    delta=np.diff(gauge,axis=0);rates=delta/dt[:,None,None]
    forward=np.divide(delta[:,:,2],delta[:,:,0],out=np.full(delta.shape[:2],np.nan),where=delta[:,:,0]>0)
    reverse=np.divide(delta[:,:,3],delta[:,:,1],out=np.full(delta.shape[:2],np.nan),where=delta[:,:,1]>0)
    exit_mass=boundary[:,:,3].sum(axis=1);mass0=float(injected[-1])
    return {'times_s':times,'dt_s':dt,'midpoint_s':(times[:-1]+times[1:])/2,
            'input_mass_rate_kg_s':np.diff(injected)/dt,
            'gauge_forward_water_m3_s':rates[:,:,0],'gauge_reverse_water_m3_s':rates[:,:,1],
            'gauge_forward_mass_kg_s':rates[:,:,2],'gauge_reverse_mass_kg_s':rates[:,:,3],
            'gauge_forward_concentration_kg_m3':forward,'gauge_reverse_concentration_kg_m3':reverse,
            'normalized_exit_rate_per_s':np.diff(exit_mass)/dt/mass0,
            'exit_recovery_fraction':exit_mass/mass0,'injected_mass_kg':mass0,
            'gross_forward_crossing_fraction':gauge[-1,:,2]/mass0}
