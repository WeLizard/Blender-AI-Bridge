"""Calibrated geometry camera math. No bpy/GPU, files, numpy or model SDKs.

Pixel coordinates are CONTINUOUS top-left edges. Pixel (i,j)'s centre is
(i+.5,j+.5); project() and ray() never silently add another half-pixel.
"""
from __future__ import annotations
import math
import struct
import zlib
from .core import require, integer

AXES = {'FRONT': (0.,-1.,0.), 'BACK': (0.,1.,0.), 'LEFT': (-1.,0.,0.),
        'RIGHT': (1.,0.,0.), 'TOP': (0.,0.,1.), 'BOTTOM': (0.,0.,-1.)}


def scalar(value, low=-1e10, high=1e10):
    require(type(value) in (int,float) and math.isfinite(value) and low <= value <= high,
            'SCHEMA', 'Expected a finite number in range')
    return float(value)


def vector(value, length=3):
    require(isinstance(value,(list,tuple)) and len(value)==length, 'SCHEMA', 'Invalid vector')
    return tuple(scalar(v) for v in value)


def sub(a,b): return tuple(x-y for x,y in zip(a,b))
def dot(a,b): return sum(x*y for x,y in zip(a,b))
def cross(a,b): return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
def norm(v):
    size=math.sqrt(dot(v,v))
    require(size>1e-15 and math.isfinite(size),'INVALID_GEOMETRY','Degenerate direction')
    return tuple(x/size for x in v)


def mul(a,b): return [[sum(a[i][k]*b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
def apply(a,v): return [sum(row[k]*v[k] for k in range(4)) for row in a]


def inverse(matrix):
    require(len(matrix)==4 and all(len(r)==4 for r in matrix),'INVALID_GEOMETRY','Invalid matrix')
    a=[[scalar(x) for x in row]+[float(i==j) for j in range(4)] for i,row in enumerate(matrix)]
    for i in range(4):
        pivot=max(range(i,4),key=lambda k:abs(a[k][i]))
        require(abs(a[pivot][i])>1e-15,'INVALID_GEOMETRY','Singular camera matrix')
        a[i],a[pivot]=a[pivot],a[i]
        divisor=a[i][i]; a[i]=[x/divisor for x in a[i]]
        for j in range(4):
            if i!=j:
                factor=a[j][i]; a[j]=[x-factor*y for x,y in zip(a[j],a[i])]
    return [row[4:] for row in a]


def frame(points, *, axis='FRONT', projection='ORTHO', width=512, height=512, margin=1.15):
    require(axis in AXES,'SCHEMA','Unknown axis')
    require(projection in ('ORTHO','PERSP'),'SCHEMA','Unknown projection')
    integer(width,64,1024); integer(height,64,1024); margin=scalar(margin,1.01,3.)
    require(bool(points),'EMPTY_GEOMETRY','No vertices to frame')
    points=[vector(p) for p in points]
    lo=[min(p[i] for p in points) for i in range(3)]
    hi=[max(p[i] for p in points) for i in range(3)]
    centre=tuple((a+b)/2 for a,b in zip(lo,hi)); back=AXES[axis]
    up=(0.,1.,0.) if axis in ('TOP','BOTTOM') else (0.,0.,1.)
    right=norm(cross(up,back)); up=cross(back,right)
    local=[(dot(sub(p,centre),right),dot(sub(p,centre),up),dot(sub(p,centre),back)) for p in points]
    radius=max(math.sqrt(dot(v,v)) for v in local)
    require(radius>=1e-7,'INVALID_GEOMETRY','Degenerate framing bounds')
    aspect=width/height
    half_y=max(max(abs(y),abs(x)/aspect) for x,y,z in local)*margin
    half_y=max(half_y,radius*1e-4)
    fy=1./math.tan(math.radians(45.)/2); fx=fy/aspect
    distance=(radius*3. if projection=='ORTHO' else
              max(z+margin*max(abs(x)*fx,abs(y)*fy) for x,y,z in local)+radius*.01)
    near=max(radius*1e-5,distance-max(v[2] for v in local)-radius*.02)
    far=distance-min(v[2] for v in local)+radius*.02
    require(0<near<far,'INVALID_GEOMETRY','Invalid clipping planes')
    eye=tuple(centre[i]+back[i]*distance for i in range(3))
    view=[[*r,-dot(r,eye)] for r in (right,up,back)]+[[0.,0.,0.,1.]]
    if projection=='ORTHO':
        proj=[[1/(half_y*aspect),0.,0.,0.],[0.,1/half_y,0.,0.],
              [0.,0.,-2/(far-near),-(far+near)/(far-near)],[0.,0.,0.,1.]]
    else:
        proj=[[fx,0.,0.,0.],[0.,fy,0.,0.],
              [0.,0.,-(far+near)/(far-near),-2*far*near/(far-near)],[0.,0.,-1.,0.]]
    vp=mul(proj,view)
    return {'axis':axis,'projection_type':projection,'width':width,'height':height,
            'margin':margin,'view_matrix':view,'projection_matrix':proj,
            'view_projection':vp,'inverse_view_projection':inverse(vp),
            'camera_world_matrix':inverse(view),'clip_near':near,'clip_far':far,
            'world_bounds':[lo,hi],'pixel_convention':'continuous_top_left_edges',
            'pixel_aspect':[1.,1.], 'vertical_fov_degrees':45. if projection=='PERSP' else None,
            'world_units_per_pixel':2*half_y/height if projection=='ORTHO' else None}


def project(camera, point):
    p=apply(camera['view_projection'],[*vector(point),1.]); w=p[3]
    if w<=1e-15: return {'pixel_xy':None,'in_frame':False,'depth_ndc':None}
    x,y,z=(p[i]/w for i in range(3))
    px,py=(x+1)*camera['width']/2,(1-y)*camera['height']/2
    return {'pixel_xy':[px,py],'depth_ndc':z,
            'in_frame':0<=px<camera['width'] and 0<=py<camera['height'] and -1<=z<=1}


def ray(camera,pixel):
    x,y=vector(pixel,2)
    require(0<=x<camera['width'] and 0<=y<camera['height'],'SCHEMA','Pixel is outside image')
    nx,ny=2*x/camera['width']-1,1-2*y/camera['height']
    points=[]
    for nz in (-1.,1.):
        p=apply(camera['inverse_view_projection'],[nx,ny,nz,1.])
        require(abs(p[3])>1e-15,'INVALID_GEOMETRY','Invalid ray projection')
        points.append(tuple(v/p[3] for v in p[:3]))
    delta=sub(points[1],points[0]); distance=math.sqrt(dot(delta,delta))
    return points[0],norm(delta),distance


def triangle_hit(origin,direction,a,b,c,maximum):
    """Double-sided ray/triangle intersection, restricted to the clip segment."""
    edge1,edge2=sub(b,a),sub(c,a); p=cross(direction,edge2); det=dot(edge1,p)
    scale=math.sqrt(dot(edge1,edge1)*dot(edge2,edge2))
    if scale<=1e-30 or abs(det)<=1e-12*scale: return None
    tvec=sub(origin,a); u=dot(tvec,p)/det
    if u < -1e-9 or u > 1+1e-9: return None
    q=cross(tvec,edge1); v=dot(direction,q)/det
    if v < -1e-9 or u+v > 1+1e-9: return None
    t=dot(edge2,q)/det
    if t<0 or t>maximum: return None
    return t,tuple(origin[i]+t*direction[i] for i in range(3)),norm(cross(edge1,edge2))


def encode_png(width,height,rgba):
    """RGBA8 top-to-bottom input; no Image datablock or files are created."""
    integer(width,64,1024); integer(height,64,1024)
    require(len(rgba)==width*height*4,'INVALID_IMAGE','Wrong RGBA byte count')
    def chunk(kind,payload):
        return struct.pack('>I',len(payload))+kind+payload+struct.pack('>I',zlib.crc32(kind+payload)&0xffffffff)
    stride=width*4
    raw=b''.join(b'\0'+rgba[y*stride:(y+1)*stride] for y in range(height))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>2I5B',width,height,8,6,0,0,0))+
            chunk(b'sRGB',b'\0')+chunk(b'IDAT',zlib.compress(raw,6))+chunk(b'IEND',b''))
