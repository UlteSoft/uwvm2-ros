/** Shared entry point for a compile-time route table and its private WrosDeployer site protocol. */
#include "agibot_provider.h"
#include <charconv>
#include <climits>
#include <poll.h>
#include <sys/socket.h>
namespace s=uwvm2::imported::ros::scene;
namespace a=s::agibot;
namespace {
class ros_peer
{
    int socket_;
    std::array<std::uint64_t,4> digest_;
    std::uint64_t sequence_{};
    static void number(std::uint8_t* p,std::uint64_t n,unsigned bytes)
    {for(unsigned i{};i<bytes;++i)p[i]=static_cast<std::uint8_t>(n>>(8*i));}
    template<bool Sending,class Byte>
    bool transfer(std::span<Byte> bytes,std::uint64_t deadline)
    {
        while(!bytes.empty())
        {
            auto now=a::monotonic_ns();
            if(!now||now>=deadline)return false;
            ssize_t n;
            if constexpr(Sending)n=::send(socket_,bytes.data(),bytes.size(),MSG_DONTWAIT|MSG_NOSIGNAL);
            else n=::recv(socket_,bytes.data(),bytes.size(),MSG_DONTWAIT);
            if(n>0){bytes=bytes.subspan(static_cast<std::size_t>(n));continue;}
            if(n==0 || (errno!=EINTR && errno!=EAGAIN && errno!=EWOULDBLOCK))return false;
            pollfd fd{socket_,Sending?POLLOUT:POLLIN,0};
            if(::poll(&fd,1,static_cast<int>(std::min<std::uint64_t>(INT_MAX,(deadline-now+999999)/1000000)))<0 && errno!=EINTR)return false;
        }
        return true;
    }
    int begin_call(unsigned op,s::wire::bytes input,std::size_t limit,std::size_t& length,std::uint64_t deadline)
    {
        std::array<std::uint8_t,64> header{};
        std::copy(magic.begin(),magic.end(),header.begin());
        for(unsigned i{};i<4;++i)number(header.data()+8+i*8,digest_[i],8);
        number(header.data()+40,op,4);number(header.data()+44,input.size(),4);
        number(header.data()+48,deadline,8);number(header.data()+56,++sequence_,8);
        if(!transfer<true>(std::span<std::uint8_t>{header},deadline)||!transfer<true>(input,deadline))return 13;
        auto reply=header;
        if(!transfer<false>(std::span<std::uint8_t>{reply},deadline))return 13;
        auto n=a::pages::integer(reply,44,4);
        number(header.data()+40,op|0x80000000u,4);number(header.data()+44,n,4);
        if(header!=reply||n>limit)return 13;
        length=static_cast<std::size_t>(n);
        return 0;
    }
    int call(unsigned op,s::wire::bytes input,std::span<std::uint8_t> out,std::size_t& length,std::uint64_t deadline)
    {
        if(begin_call(op,input,out.size(),length,deadline))return 13;
        return transfer<false>(out.first(length),deadline)?0:13;
    }
public:
    ros_peer(int fd,a::endpoint const& route):socket_{fd},digest_{route.digest}{}
    int transact(s::wire::bytes data,std::span<std::uint8_t> output,std::size_t& n,std::uint64_t until)
    {return call(1,data,output,n,until);}
    // The authenticated route sets a ceiling, not the size of every snapshot.
    // Check the echoed request and length before reserving any response bytes.
    int transact_paged(s::wire::bytes data,std::vector<std::uint8_t>& output,std::size_t limit,std::uint64_t until)
    {
        std::size_t length{};
        if(begin_call(1,data,limit,length,until))return 13;
        if(length>output.capacity())output=std::vector<std::uint8_t>(length);
        else output.resize(length);
        return transfer<false>(std::span{output},until)?0:13;
    }
    bool arm_device_watchdog(s::wire::bytes data,std::uint64_t until)
    {std::size_t n{};return call(2,data,{},n,until)==0;}
    void safe_stop() {std::size_t n{};(void)call(3,{},{},n,a::monotonic_ns()+100000000u);}
};
}
int main(int argc,char** argv)
{
    if(argc!=8 && argc!=9)return 22;
    int observation_fd{-1};
    if(argc==9)
    {
        std::string_view arg=argv[8];
        auto r=std::from_chars(arg.data(),arg.data()+arg.size(),observation_fd);
        if(r.ec!=std::errc{} || r.ptr!=arg.data()+arg.size() || observation_fd<3)return 22;
    }
    std::array<std::uint64_t,6> numbers{};
    for(unsigned i{};i<numbers.size();++i)
    {
        std::string_view arg=argv[i+(i<4?1:2)];
        auto r=std::from_chars(arg.data(),arg.data()+arg.size(),numbers[i]);
        if(r.ec!=std::errc{} || r.ptr!=arg.data()+arg.size())return 22;
    }
    auto at=std::lower_bound(std::begin(names),std::end(names),std::string_view(argv[5]));
    if(at==std::end(names)||*at!=argv[5]||numbers[0]>INT_MAX||numbers[5]>INT_MAX||numbers[4]>a::max_frame)return 22;
    auto const& endpoint=contracts[at-std::begin(names)];
    ros_peer backend(static_cast<int>(numbers[5]),endpoint);
    return a::serve(static_cast<int>(numbers[0]),{numbers[1],numbers[2],numbers[3]},endpoint,backend,numbers[4],observation_fd);
}
