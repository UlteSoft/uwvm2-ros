/** Test the real ROS stream header and page cache on a private socket pair. */
#define main robot_state_driver_entry
#include "../../tools/ros_scene/robot_state_driver.cpp"
#undef main

#include <chrono>
#include <cstdio>
#include <cstdlib>

namespace
{
    constexpr auto selected=std::find(std::begin(names),std::end(names),"agility-digit-site-full@1.0.0:read:/state");
    static_assert(selected!=std::end(names));
    constexpr auto const& route=contracts[selected-std::begin(names)];
    constexpr std::uint64_t until=INT64_MAX;
    constexpr std::size_t limit=2u*1024u*1024u;
    using bytes=std::vector<std::uint8_t>;
    using header=std::array<std::uint8_t,64>;
    using page=std::array<std::uint8_t,128>;

    void check(bool valid, int line=__builtin_LINE())
    {
        if(!valid){std::fprintf(stderr,"paged transfer check failed at line %d\n",line);std::abort();}
    }

    // A successful WRJ1 response with 24 names, positions and velocities.
    bytes snapshot(unsigned frame)
    {
        bytes data(25);
        std::memcpy(data.data()+1,"WRJ1",4);
        for(unsigned i{};i<4;++i)data[5+i]=static_cast<std::uint8_t>(route.version>>(8*i));
        data[17]=24;
        data[19]=3;
        data[21]=static_cast<std::uint8_t>(frame);
        data.insert(data.end(),frame,'f');
        for(unsigned j{};j<24;++j)
        {
            data.insert(data.end(),{4,'j','o','i',static_cast<std::uint8_t>('A'+j)});
        }
        data.resize(data.size()+24*16);
        check(a::valid_payload(route,true,data));
        return data;
    }

    struct connection
    {
        int fds[2];
        connection(){check(!::socketpair(AF_UNIX,SOCK_STREAM,0,fds));}
        connection(connection const&)=delete;
        ~connection(){::close(fds[0]);::close(fds[1]);}
        void send_all(s::wire::bytes data) const
        {
            while(!data.empty())
            {
                auto n=::send(fds[1],data.data(),data.size(),MSG_NOSIGNAL);
                check(n>0);
                data=data.subspan(static_cast<std::size_t>(n));
            }
        }
    };

    header request(std::uint64_t sequence)
    {
        header h{};
        auto put=[&](unsigned pos,std::uint64_t word)
        {
            for(unsigned i{};i<8;++i)h[pos+i]=static_cast<std::uint8_t>(word>>(8*i));
        };
        std::memcpy(h.data(),"WRSPEER1",8);
        for(unsigned i{};i<4;++i)put(8+8*i,route.digest[i]);
        h[40]=1;
        put(48,until);
        put(56,sequence);
        return h;
    }

    void respond(connection const& link,std::uint64_t seq,std::uint32_t n,s::wire::bytes body,bool mismatch=false)
    {
        auto h=request(seq);
        h[43]=0x80;
        if(mismatch)h[8]^=1;
        for(unsigned i{};i<4;++i)h[44+i]=static_cast<std::uint8_t>(n>>(8*i));
        link.send_all(h);
        link.send_all(body);
    }

    template<class Backend>
    bool commit(a::transfer& value,Backend& backend,std::uint64_t token,std::size_t ceiling,
                std::span<std::uint8_t> out,std::size_t& size)
    {
        return value.exchange(route,{a::pages::commit,token,0,0,{}},out,size,1,until,ceiling,backend);
    }

    void roundtrips(unsigned repeats,std::size_t ceiling)
    {
        connection link;
        ros_peer peer(link.fds[0],route);
        a::transfer value;
        bytes const large=snapshot(15),small=snapshot(1);
        page out{};
        std::size_t size{};
        for(unsigned token=1;token<=repeats;++token)
        {
            auto const& expected=token%2?large:small;
            auto total=static_cast<std::uint32_t>(expected.size());
            respond(link,token,total,expected);
            check(commit(value,peer,token,ceiling,out,size));
            header h{};
            check(::recv(link.fds[1],h.data(),h.size(),MSG_WAITALL)==sizeof(h) && h==request(token));
            std::uint32_t offset{};
            for(;;)
            {
                a::pages::part p{};
                check(a::pages::parse(std::span{out}.first(size),true,p) && p.action==a::pages::data);
                check(p.token==token && p.total==total && p.offset==offset && !p.body.empty());
                check(std::equal(p.body.begin(),p.body.end(),expected.begin()+offset));
                offset+=static_cast<std::uint32_t>(p.body.size());
                if(offset==total)break;
                check(value.exchange(route,{a::pages::fetch,token,offset,total,{}},out,size,1,until,ceiling,peer));
            }
            check(!commit(value,peer,token,ceiling,out,size));
            check(!value.exchange(route,{a::pages::fetch,token,total,total,{}},out,size,1,until,ceiling,peer));
        }
    }

    void rejected(bool mismatch,bool malformed,bool truncated,bool oversized)
    {
        connection link;
        ros_peer peer(link.fds[0],route);
        auto reply=snapshot(15);
        auto const n=static_cast<std::uint32_t>(reply.size());
        if(malformed)reply[1]='!';
        if(truncated)reply.pop_back();
        respond(link,1,n,reply,mismatch);
        check(!::shutdown(link.fds[1],SHUT_WR));
        a::transfer value;
        page out{};
        std::size_t size{};
        auto const ceiling=n-unsigned(oversized);
        check(!commit(value,peer,1,ceiling,out,size));
        check(!commit(value,peer,1,ceiling,out,size));
        check(!value.exchange(route,{a::pages::fetch,1,1,n,{}},out,size,1,until,limit,peer));
    }

    struct fixed_backend
    {
        bytes packet=snapshot(1);
        int transact(s::wire::bytes input,std::span<std::uint8_t> out,std::size_t& length,std::uint64_t bound)
        {
            check(input.empty() && bound==until && out.size()==packet.size());
            std::copy(packet.begin(),packet.end(),out.begin());
            length=packet.size();
            return 0;
        }
    };

    void fixed_span()
    {
        fixed_backend peer;
        a::transfer value;
        page out{};
        std::size_t size{};
        check(commit(value,peer,1,peer.packet.size(),out,size));
        a::pages::part p{};
        check(a::pages::parse(std::span{out}.first(size),true,p) && p.total==peer.packet.size());
    }
}

int main(int argc,char** argv)
{
    if(argc==2 && std::string_view(argv[1])=="--benchmark")
    {
        for(auto ceiling:{std::size_t{4096},limit})
        {
            constexpr unsigned repeats=2048;
            auto start=std::chrono::steady_clock::now();
            roundtrips(repeats,ceiling);
            auto elapsed=std::chrono::steady_clock::now()-start;
            auto ns=std::chrono::duration_cast<std::chrono::nanoseconds>(elapsed).count();
            std::printf("%zu %u %lld\n",ceiling,repeats,static_cast<long long>(ns));
        }
        return 0;
    }
    check(argc==1);
    roundtrips(5,544);
    roundtrips(5,limit);
    fixed_span();
    rejected(true,false,false,false);
    rejected(false,true,false,false);
    rejected(false,false,true,false);
    rejected(false,false,false,true);
    std::puts("PASS paged ROS replies, exact limit, shrinking snapshots, fixed backend, incomplete replies");
}
