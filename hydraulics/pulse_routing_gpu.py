"""Sparse GPU boundary forcing and routing diagnostics; no full-grid downloads."""
import math
import numpy as np
from numba import cuda,float64


@cuda.jit(cache=True,fastmath=False)
def inject(h,m,indices,addition):
    k=cuda.grid(1)
    if k<indices.size:
        i=indices[k]
        if h[i]>1e-6:m[i]+=addition*h[i]


@cuda.jit(cache=True,fastmath=False)
def clamp(h,m,indices,targets,area,cumulative,delta):
    k=cuda.grid(1)
    if k<indices.size:
        i=indices[k];old=h[i];difference=targets[k]-old
        removed=m[i]*(-difference)/old if difference<0 and old>0 else 0.
        h[i]=targets[k];m[i]-=removed
        delta[k,0]=max(0.,difference)*area;delta[k,1]=max(0.,-difference)*area
        delta[k,2]=0.;delta[k,3]=removed*area
        for j in range(4):cumulative[k,j]+=delta[k,j]


@cuda.jit(cache=True,fastmath=False)
def integrate(h,m,qx,qy,indices,orientation,sign,cols,dx,dt,cumulative):
    k=cuda.grid(1)
    if k<indices.size:
        i=indices[k];q=(qx[i] if orientation[k]==0 else qy[i])*dx
        donor=i if q>=0 else i+(1 if orientation[k]==0 else cols)
        c=m[donor]/h[donor] if h[donor]>1e-12 else 0.
        f=q*sign[k]
        cumulative[k,0]+=dt*max(f,0.);cumulative[k,1]+=dt*max(-f,0.)
        cumulative[k,2]+=dt*max(f,0.)*c;cumulative[k,3]+=dt*max(-f,0.)*c


@cuda.jit(cache=True,fastmath=False)
def reduce_groups(values,offsets,output):
    g=cuda.blockIdx.x;t=cuda.threadIdx.x;shared=cuda.shared.array((4,256),float64)
    for j in range(4):shared[j,t]=0.
    for k in range(offsets[g]+t,offsets[g+1],256):
        for j in range(4):shared[j,t]+=values[k,j]
    cuda.syncthreads();stride=128
    while stride:
        if t<stride:
            for j in range(4):shared[j,t]+=shared[j,t+stride]
        cuda.syncthreads();stride//=2
    if t==0:
        for j in range(4):output[g,j]=shared[j,0]


@cuda.jit(cache=True,fastmath=False)
def reduce_zones(h,m,indices,offsets,area,output):
    g=cuda.blockIdx.x;t=cuda.threadIdx.x;shared=cuda.shared.array((2,256),float64)
    shared[0,t]=0.;shared[1,t]=0.
    for k in range(offsets[g]+t,offsets[g+1],256):
        i=indices[k];shared[0,t]+=h[i]*area;shared[1,t]+=m[i]*area
    cuda.syncthreads();stride=128
    while stride:
        if t<stride:
            shared[0,t]+=shared[0,t+stride];shared[1,t]+=shared[1,t+stride]
        cuda.syncthreads();stride//=2
    if t==0:output[g,0]=shared[0,0];output[g,1]=shared[1,0]


class DeviceRecorder:
    def __init__(self,p,h,m,qx,qy):
        self.p=p;self.h=h;self.m=m;self.qx=qx;self.qy=qy
        for name in ('bi','bo','gi','go','zi','zo','si','orient','sign'):
            setattr(self,name,cuda.to_device(getattr(p,name)))
        self.bc=cuda.to_device(p.bcum);self.gc=cuda.to_device(p.gcum);self.bd=cuda.to_device(p.bdelta)
        self.target=cuda.device_array(len(p.bi),np.float64);self.source_depth=cuda.device_array(len(p.si),np.float64)
        self.delta_offsets=cuda.to_device(np.array([0,len(p.bi)],np.int32))
        self.delta_output=cuda.device_array((1,4),np.float64)
        self.bout=cuda.device_array((len(p.boundaries),4),np.float64)
        self.gout=cuda.device_array((len(p.gauges),4),np.float64)
        self.zout=cuda.device_array((len(p.zones),2),np.float64)
        self.pi=cuda.to_device(p.pi);self.pout=cuda.device_array(len(p.pi),np.float64)

    def reset_boundary_counters(self):self.bc.copy_to_device(np.zeros_like(self.p.bcum))

    def inject(self,mass):
        gather[(len(self.p.si)+255)//256,256](self.h,self.si,self.source_depth)
        depth=self.source_depth.copy_to_host();total=depth[depth>1e-6].sum()
        if total<=0:raise ValueError('Tracer source became dry')
        inject[(len(self.p.si)+255)//256,256](self.h,self.m,self.si,mass/(total*self.p.area))

    def clamp(self,targets):
        self.target.copy_to_device(targets)
        clamp[(len(targets)+255)//256,256](self.h,self.m,self.bi,self.target,self.p.area,self.bc,self.bd)
        reduce_groups[1,256](self.bd,self.delta_offsets,self.delta_output)
        return self.delta_output.copy_to_host()[0]

    def integrate(self,dt):
        integrate[(len(self.p.gi)+255)//256,256](self.h,self.m,self.qx,self.qy,self.gi,self.orient,self.sign,self.p.shape[1],self.p.dx,dt,self.gc)

    def measure(self):
        reduce_groups[len(self.p.boundaries),256](self.bc,self.bo,self.bout)
        reduce_groups[len(self.p.gauges),256](self.gc,self.go,self.gout)
        reduce_zones[len(self.p.zones),256](self.h,self.m,self.zi,self.zo,self.p.area,self.zout)
        return self.bout.copy_to_host(),self.gout.copy_to_host(),self.zout.copy_to_host()

    def points(self):
        gather[(len(self.p.pi)+255)//256,256](self.h,self.pi,self.pout)
        return self.pout.copy_to_host()


@cuda.jit(cache=True)
def gather(h,indices,out):
    k=cuda.grid(1)
    if k<indices.size:out[k]=h[indices[k]]
