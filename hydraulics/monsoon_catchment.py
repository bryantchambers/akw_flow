"""Conservative rainfall-runoff bucket and exploratory DEM catchment delineation."""
import heapq
import math
import numpy as np


def drainage(elevation, dx):
    """Priority-fill depressions and return downstream neighbor and drainage area.

    The fill modifies a coarse catchment routing copy only. Flats drain toward
    the priority-flood parent, giving a stable tie break with no directed cycles.
    """
    z = np.asarray(elevation,dtype=float)
    rows,cols = z.shape
    valid = np.isfinite(z)
    visited = ~valid.copy()
    filled = z.copy()
    receiver = np.full(z.size,-1,dtype='int32')
    ranks = np.full(z.size,-1,dtype='int32')
    order = []
    heap = []
    offsets = [(dr,dc,math.hypot(dr,dc)*dx) for dr in (-1,0,1) for dc in (-1,0,1) if dr or dc]
    for r,c in zip(*np.where(valid)):
        if r==0 or c==0 or r==rows-1 or c==cols-1 or not valid[r-1:r+2,c-1:c+2].all():
            visited[r,c]=True
            heapq.heappush(heap,(z[r,c],int(r),int(c)))
    while heap:
        value,r,c = heapq.heappop(heap)
        i = r*cols+c
        ranks[i] = len(order)
        order.append(i)
        best = 0.
        for dr,dc,distance in offsets:
            rr,cc=r+dr,c+dc
            if rr<0 or rr>=rows or cc<0 or cc>=cols or not valid[rr,cc]:
                continue
            j=rr*cols+cc
            if ranks[j]>=0 and receiver[i]>=0:
                slope=(value-filled[rr,cc])/distance
                if slope>best:
                    receiver[i]=j
                    best=slope
            elif not visited[rr,cc]:
                visited[rr,cc]=True
                filled[rr,cc]=max(z[rr,cc],value)
                receiver[j]=i
                heapq.heappush(heap,(filled[rr,cc],rr,cc))
    if len(order)!=np.count_nonzero(valid):
        raise ValueError('Coarse terrain drainage did not reach all valid cells')
    accumulation = valid.ravel().astype(float)*dx**2
    for i in reversed(order):
        if receiver[i]>=0:
            accumulation[receiver[i]]+=accumulation[i]
    return filled,receiver,np.asarray(order,dtype='int32'),accumulation.reshape(z.shape)


def contributing_cells(receiver, order, outlet, shape):
    mask = np.zeros(receiver.size,dtype=bool)
    mask[outlet] = True
    for i in order:
        if i!=outlet and receiver[i]>=0:
            mask[i]=mask[receiver[i]]
    return mask.reshape(shape)


def reservoir_step(storage, input_mm, hours, residence_h):
    """Exact response of a linear reservoir to constant input on an interval."""
    fraction=-math.expm1(-hours/residence_h)
    ending=storage*(1-fraction)+(input_mm/hours)*residence_h*fraction
    return ending,storage+input_mm-ending


def catchment_balance(depth_mm, area_m2, hours=1., soil_capacity_mm=100., infiltration_mm_h=8.,
                      soil_drain_h=72., fast_h=8., slow_h=96., potential_et_mm_day=4.,
                      initial_fraction=.30):
    """Carry one soil store and two runoff stores across the whole record."""
    if (not all(math.isfinite(x) and x>0 for x in
                (area_m2,hours,soil_capacity_mm,soil_drain_h,fast_h,slow_h)) or
        not all(math.isfinite(x) and x>=0 for x in (infiltration_mm_h,potential_et_mm_day)) or
        not 0<=initial_fraction<=1):
        raise ValueError('Invalid lumped catchment parameters')
    soil=soil_capacity_mm*initial_fraction
    init=soil
    fast=slow=0.
    records=[]
    total_rain=total_et=total_out=0.
    for depth in depth_mm:
        if not math.isfinite(depth) or depth<0:
            raise ValueError('Missing or negative catchment rainfall')
        total_rain+=depth
        et=min(soil,potential_et_mm_day*hours/24.)
        soil-=et
        total_et+=et
        drainage=soil*(-math.expm1(-hours/soil_drain_h))
        soil-=drainage
        intake=min(depth,infiltration_mm_h*hours,max(0.,soil_capacity_mm-soil))
        soil+=intake
        fast,to_fast=reservoir_step(fast,depth-intake,hours,fast_h)
        slow,to_slow=reservoir_step(slow,drainage,hours,slow_h)
        out=to_fast+to_slow
        total_out+=out
        records.append({'soil_fraction':soil/soil_capacity_mm,
                        'inflow_m3_s':out/1000*area_m2/(3600*hours),
                        'quick_mm':to_fast,'delayed_mm':to_slow})
    budget={'initial_storage_mm':init,'precipitation_mm':total_rain,'evaporation_mm':total_et,
            'runoff_mm':total_out,'final_storage_mm':soil+fast+slow}
    budget['residual_mm']=init+total_rain-total_et-total_out-(soil+fast+slow)
    if abs(budget['residual_mm'])>1e-8*max(1.,total_rain):
        raise RuntimeError('Catchment mass balance did not close')
    return records,budget
